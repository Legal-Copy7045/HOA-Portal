"""Vendor onboarding (decision D79).

The board or manager invites a vendor (name, email, kind of work). The vendor
gets one emailed link to a public form, the only portal page besides the
sign-in steps that opens without signing in (D79 amends CLAUDE.md). The link
works until it expires (rule ``vendor.onboarding_link_days``) or the vendor
submits, whichever comes first; sending a new link ends the old one. The
vendor fills in who they are, how they are taxed, where checks go, their
insurance, licences and any conflict of interest, uploads PDFs (W-9,
certificates) and accepts the association's vendor terms. Two different
board members then approve before the vendor is active; either may return it
to the vendor with a reason (a new link) or decline it.

Functions other areas call (stable):

* ``w9_on_file(vendor)``, ``w9_received_on(vendor)``: a current W-9 is held.
* ``coi_current(vendor, on=None)``: the general liability certificate covers
  that day (renewal reminders).
* ``required_documents(vendor)``: the item keys this vendor must provide.
* ``is_active(vendor)``: may be paid (approved, or older than this feature).
* ``eligible_for_1099(vendor)``: True, False, or None when not yet known.
* ``invoice_block_reason(vendor)``: why its invoices cannot be approved or
  paid, or None.
* ``person_conflicted(user, vendor_id)``: the conflict hook (D65).

Never stored or logged: a taxpayer identification number (the portal never
asks for one as a field and refuses text that looks like one), bank account
numbers (vendors are paid by check to the remit address only). Vendor tax
forms (0.55): the W-9 round also records the kind of number (SSN or EIN) and
its last four digits, to match the W-9 when the 1099s are filed; the full
number exists only inside the encrypted W-9 PDF, which only a board member
with a fresh second factor opens (audited as ``vendor.w9_viewed``).
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import hmac
import json
import logging
import re
from dataclasses import dataclass

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Max
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import salted_hmac

from audit.actions import ActionSpec, register
from audit.services import record_event
from comms import mailhold
from core import policy, request_cache
from core.policy import SYSTEM, require
from operations import vendor_crypto
from operations.models import (
    OPEN_ROUND_STATES,
    VENDOR_EDITABLE_STATES,
    Decision,
    DisposalStep,
    EntityType,
    LinkEnd,
    OnboardingDecision,
    OnboardingLink,
    OnboardingRound,
    OnboardingSubmission,
    ProfileStatus,
    RoundMode,
    RoundStatus,
    TinType,
    Vendor,
    VendorConflict,
    VendorFile,
    VendorFileDisposal,
    VendorFileScan,
    VendorProfile,
    VendorRequirement,
    VendorTerms,
    VendorType,
)

logger = logging.getLogger(__name__)

FEATURE = "vendor_onboarding"
APPROVALS_NEEDED = 2  # at the High security level (D111); see approvals_needed()


RULE = "vendor.activate"  # its approval rule (D181, core.approval_rules)
W9_RULE = "vendor.w9_dispose"


def approvals_needed() -> int:
    """Board approvals that activate a vendor, from its approval rule
    (D181; by default two at High, one at Medium and Low). Never the board
    member who sent the link (unless the rule is set to one board member),
    nor who added the vendor while enough others can (``started_by``),
    nor anyone named in the conflict-of-interest disclosure."""
    from core import approval_rules

    return approval_rules.approvals_needed(RULE)


MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_FILES_PER_ROUND = 30
SESSION_SECONDS = 2 * 60 * 60

PREPARER_CAVEAT = (
    "Orientation only, not tax advice: the association's tax preparer should confirm which "
    "vendors get a Form 1099 and the current IRS thresholds and forms."
)
# The IRS revision of Form W-9 vendors confirm they used. Check irs.gov when
# the IRS publishes a new one (the preparer should confirm).
CURRENT_W9_REVISION = "Rev. March 2024"


class OnboardingError(ValueError):
    """A refusal whose message is safe to show."""


# --- Audit actions (ids and counts only; never names, emails or numbers) ---------------

for _spec in (
    ActionSpec("vendor.invited", "Vendor invited to onboarding", frozenset({"round_id"})),
    ActionSpec(
        "vendor.onboarding_link_created",
        "Vendor onboarding link created",
        frozenset({"round_id", "link_id", "replaced"}),
    ),
    ActionSpec(
        "vendor.onboarding_link_sent", "Vendor onboarding link emailed", frozenset({"link_id"})
    ),
    ActionSpec(
        "vendor.onboarding_link_opened", "Vendor onboarding link opened", frozenset({"link_id"})
    ),
    ActionSpec(
        "vendor.onboarding_update_requested",
        "Vendor asked to update documents",
        frozenset({"round_id", "items"}),
    ),
    ActionSpec(
        "vendor.onboarding_file_uploaded",
        "Vendor uploaded a document",
        frozenset({"round_id", "file_id", "kind", "scan"}),
    ),
    ActionSpec(
        "vendor.onboarding_submitted",
        "Vendor submitted onboarding",
        frozenset({"round_id", "submission_id"}),
    ),
    ActionSpec(
        "vendor.onboarding_without_form",
        "Vendor sent for approval without the form",
        frozenset({"round_id", "submission_id", "vendor_type"}),
    ),
    ActionSpec(
        "vendor.onboarding_decided",
        "Vendor onboarding decision",
        frozenset({"submission_id", "decision", "have", "need", "standing_id"}),
    ),
    ActionSpec(
        "vendor.onboarding_activated",
        "Vendor approved and active",
        frozenset({"round_id", "payee_changed"}),
    ),
    ActionSpec(
        "vendor.onboarding_cancelled", "Vendor onboarding canceled", frozenset({"round_id"})
    ),
    ActionSpec("vendor.onboarding_dropped", "Vendor set aside, not being added", frozenset()),
    ActionSpec(
        "vendor.conflict_linked",
        "Person linked to a vendor's conflict disclosure",
        frozenset({"person_id", "removed"}),
    ),
    ActionSpec(
        "vendor.requirement_set",
        "Vendor document requirement set",
        frozenset({"vendor_type", "item", "required"}),
    ),
    ActionSpec("vendor.terms_saved", "Vendor terms saved", frozenset({"version"})),
    ActionSpec(
        "vendor.document_viewed",
        "Vendor document opened",
        frozenset({"file_id", "kind", "scan"}),
    ),
    ActionSpec("vendor.w9_viewed", "Vendor W-9 opened", frozenset({"file_id", "scan"})),
    ActionSpec(
        "vendor.w9_recorded",
        "W-9 received by the association recorded for approval",
        frozenset({"round_id", "file_id"}),
    ),
    ActionSpec("vendor.file_summary_downloaded", "Vendor file summary downloaded"),
    ActionSpec(
        "vendor.document_disposal",
        "Vendor document disposal step",
        frozenset({"file_id", "step"}),
    ),
    ActionSpec(
        "vendor.files_reencrypted", "Vendor documents re-encrypted", frozenset({"count", "skipped"})
    ),
):
    register(_spec)


# --- What vendors provide: data with citations ------------------------------------------


@dataclass(frozen=True)
class Item:
    key: str
    label: str
    help: str
    file_kind: str = ""  # the upload's kind ("" = no file)
    file_required: bool = True


ITEMS: dict[str, Item] = {
    i.key: i
    for i in (
        Item(
            "w9",
            "Form W-9 (Request for Taxpayer Identification Number)",
            "Upload your signed IRS Form W-9 as a PDF. Never type your tax ID number anywhere "
            "else on this form.",
            "w9",
        ),
        Item(
            "coi_gl",
            "Certificate of insurance: general liability",
            "A certificate (for example an ACORD 25) showing your general liability insurer, "
            "limit and expiry date.",
            "coi_gl",
        ),
        Item(
            "coi_auto",
            "Certificate of insurance: auto liability",
            "If you drive vehicles onto the community's property for the work.",
            "coi_auto",
        ),
        Item(
            "workers_comp",
            "Workers' compensation certificate or exemption",
            "A certificate of workers' compensation insurance, or, if Pennsylvania law exempts "
            "you (for example a sole proprietor with no employees), your signed exemption "
            "statement.",
            "workers_comp",
        ),
        Item(
            "hic_registration",
            "Pennsylvania Home Improvement Contractor registration",
            "Your registration number from the Pennsylvania Attorney General (PA followed by "
            "six digits). A copy of the certificate is optional.",
            "hic",
            file_required=False,
        ),
        Item(
            "licence",
            "Professional license or registration",
            "License or registration numbers that apply to the work (for example a CPA, "
            "engineer or attorney license). A copy is optional.",
            "licence",
            file_required=False,
        ),
    )
}
FILE_KINDS = {i.file_kind: i.key for i in ITEMS.values() if i.file_kind}
UPDATE_ITEMS = ("w9", "coi_gl", "coi_auto", "workers_comp", "hic_registration", "licence")

REQUIREMENT_CITATION = (
    "Association vendor policy default (board may change; cite the board resolution)"
)
# The default required set per kind of work: sensible for a Pennsylvania HOA.
# The board changes it on Vendor requirements; each change carries a citation.
DEFAULT_REQUIREMENTS: dict[str, frozenset[str]] = {
    VendorType.CONTRACTOR: frozenset({"w9", "coi_gl", "coi_auto", "workers_comp"}),
    VendorType.HOME_IMPROVEMENT: frozenset(
        {"w9", "coi_gl", "coi_auto", "workers_comp", "hic_registration"}
    ),
    VendorType.LANDSCAPING: frozenset({"w9", "coi_gl", "coi_auto", "workers_comp"}),
    VendorType.PROFESSIONAL: frozenset({"w9", "licence"}),
    VendorType.ATTORNEY: frozenset({"w9", "licence"}),
    VendorType.SUPPLIER: frozenset({"w9"}),
    VendorType.UTILITY: frozenset(),
    # Printing and mailing, texting, hosting (owner 2026-12-23): nobody comes on
    # site and these companies don't fill in a customer's form.
    VendorType.ONLINE: frozenset(),
    VendorType.OTHER: frozenset({"w9", "coi_gl"}),
}
DEFAULT_CITATIONS: dict[str, str] = {
    "w9": "IRS Form W-9 instructions; IRS Instructions for Forms 1099-MISC and 1099-NEC",
    "coi_gl": "Association vendor policy (insurance); Declaration insurance article",
    "coi_auto": "Association vendor policy (insurance)",
    "workers_comp": "Pennsylvania Workers' Compensation Act (77 P.S. § 1 et seq.)",
    "hic_registration": "Home Improvement Consumer Protection Act (73 P.S. § 517.1 et seq.)",
    "licence": "Pennsylvania professional licensing laws for the profession",
}

# Form 1099 eligibility by how the vendor is taxed (D79). Payments to
# corporations are generally not reported; attorneys' fees are reported
# whatever the entity; payments for goods only and to utilities or government
# are not. Data with its citation; the preparer decides.
CITATION_1099 = (
    "IRS Instructions for Forms 1099-MISC and 1099-NEC (payments to corporations; attorneys' "
    "fees; payments for merchandise)"
)
ENTITY_1099: dict[str, bool] = {
    EntityType.INDIVIDUAL: True,
    EntityType.SMLLC: True,
    EntityType.PARTNERSHIP: True,
    EntityType.LLC_P: True,
    EntityType.TRUST: True,
    EntityType.OTHER: True,
    EntityType.C_CORP: False,
    EntityType.S_CORP: False,
    EntityType.LLC_C: False,
    EntityType.LLC_S: False,
    EntityType.EXEMPT: False,
}
ALWAYS_1099_TYPES = frozenset({VendorType.ATTORNEY})
NEVER_1099_TYPES = frozenset({VendorType.SUPPLIER, VendorType.UTILITY})

DEFAULT_TERMS = (
    "1. The association pays approved invoices by check, mailed to the remit-to address you "
    "give here. It never asks for or keeps bank account numbers.\n"
    "2. Keep the insurance you certified in force while you work for the association, and send "
    "a new certificate before the current one expires.\n"
    "3. Tell the association at once if anything you disclosed about a conflict of interest "
    "changes.\n"
    "4. Work on the community's property follows the association's rules and the work order "
    "or contract the board approved; nothing here is a contract for any work."
)


def eligible_for_1099_types(entity_type: str, vendor_type: str) -> bool | None:
    if vendor_type in ALWAYS_1099_TYPES:
        return True
    if vendor_type in NEVER_1099_TYPES:
        return False
    if not entity_type:
        return None
    return ENTITY_1099.get(entity_type, True)


def _requirement_rows() -> dict[tuple[str, str], VendorRequirement]:
    rows: dict[tuple[str, str], VendorRequirement] = {}
    for row in VendorRequirement.objects.order_by("set_at", "id"):
        rows[(row.vendor_type, row.item)] = row
    return rows


def requirement_table() -> list[dict]:
    """Every kind of work with each item's requirement and citation."""
    rows = _requirement_rows()
    out = []
    for vtype, label in VendorType.choices:
        items = []
        for key, item in ITEMS.items():
            row = rows.get((vtype, key))
            required = row.required if row else key in DEFAULT_REQUIREMENTS.get(vtype, ())
            items.append(
                {
                    "key": key,
                    "label": item.label,
                    "required": required,
                    "citation": row.citation if row else DEFAULT_CITATIONS.get(key, ""),
                    "default": row is None,
                }
            )
        out.append({"type": vtype, "label": label, "items": items})
    return out


def required_items(vendor_type: str, entity_type: str = "") -> list[str]:
    rows = _requirement_rows()
    out = []
    for key in ITEMS:
        row = rows.get((vendor_type, key))
        required = row.required if row else key in DEFAULT_REQUIREMENTS.get(vendor_type, ())
        if key == "w9" and eligible_for_1099_types(entity_type, vendor_type):
            required = True  # a 1099 needs the W-9, whatever the table says
        if required:
            out.append(key)
    return out


def needs_no_documents(vendor_type: str) -> bool:
    """This kind of work asks for no document at all (the board's table), so
    the vendor can go to the board without the form (D-VENDOR-NO-FORM)."""
    return vendor_type in VendorType.values and not required_items(vendor_type)


def no_form_types() -> list[tuple[str, str]]:
    return [(value, label) for value, label in VendorType.choices if needs_no_documents(value)]


def not_needed(profiles) -> dict[int, set[str]]:
    """Vendor id to the documents its kind of work does not ask for, for the
    vendor list. Vendors older than onboarding are not in it."""
    cache: dict[tuple[str, str], set[str]] = {}
    out = {}
    for p in profiles:
        key = (p.vendor_type, p.entity_type)
        if key not in cache:
            cache[key] = set(ITEMS) - set(required_items(*key))
        out[p.vendor_id] = cache[key]
    return out


# --- Stable functions for other areas ---------------------------------------------------


def profile_of(vendor) -> VendorProfile | None:
    if vendor is None:
        return None
    vendor_id = vendor if isinstance(vendor, int) else vendor.pk
    if request_cache.active():
        return _page_profiles().get(vendor_id)
    return VendorProfile.objects.filter(vendor_id=vendor_id).first()


def _page_vendors() -> dict[int, Vendor]:
    """Every vendor, read once while a page is read: a page that lists many asks for
    the stored row several times each (core.request_cache; a form sent, or any
    write, reads it again)."""
    return request_cache.remember(
        "vendor_onboarding.vendors", lambda: {v.pk: v for v in Vendor.objects.all()}
    )


def _page_profiles() -> dict[int, VendorProfile]:
    return request_cache.remember(
        "vendor_onboarding.profiles", lambda: {p.vendor_id: p for p in VendorProfile.objects.all()}
    )


def _vendor(vendor) -> Vendor:
    """Always the stored row: a caller's instance may be stale (an invoice's
    cached vendor from before the approval)."""
    pk = vendor if isinstance(vendor, int) else vendor.pk
    if request_cache.active():
        found = _page_vendors().get(pk)
        if found is not None:
            return found
    return Vendor.objects.get(pk=pk)


def is_grandfathered(vendor) -> bool:
    """Created before vendor onboarding: no onboarding profile."""
    return profile_of(vendor) is None


def is_active(vendor) -> bool:
    """May have invoices approved and paid: an active vendor that two board
    members approved, or one that existed before this feature (D79)."""
    vendor = _vendor(vendor)
    if not vendor.active:
        return False
    profile = profile_of(vendor)
    return profile is None or profile.approved_at is not None


def invoice_block_reason(vendor) -> str | None:
    vendor = _vendor(vendor)
    if is_active(vendor):
        return None
    profile = profile_of(vendor)
    if profile is not None and profile.approved_at is None:
        return (
            f"{vendor.name} isn't an approved vendor yet: its onboarding needs the board's "
            "approval before its invoices can be approved or paid."
        )
    return f"{vendor.name} is inactive, so its invoices can't be approved or paid."


def _disposed_file_ids() -> set[int]:
    return set(
        VendorFileDisposal.objects.filter(step=DisposalStep.CONFIRM).values_list(
            "file_id", flat=True
        )
    )


def w9_received_on(vendor) -> datetime.date | None:
    vendor = _vendor(vendor)
    profile = profile_of(vendor)
    if profile is None:
        return None
    if profile.w9_file_id and profile.w9_file_id in _disposed_file_ids():
        return None
    return profile.w9_received_on


def w9_on_file(vendor) -> bool:
    """A W-9 is held: the approved onboarding's, or for a vendor older than
    onboarding the board's own tick (Vendor.w9_on_file)."""
    vendor = _vendor(vendor)
    profile = profile_of(vendor)
    if profile is None or profile.w9_file_id is None:
        # Older than onboarding, or onboarded without a W-9 upload yet: the
        # board's own tick on the vendor record.
        if profile is not None and profile.w9_received_on:
            return True
        return bool(vendor.w9_on_file)
    return w9_received_on(vendor) is not None


def coi_expires_on(vendor) -> datetime.date | None:
    """The certificate of insurance expiry: the later of the approved
    onboarding's and the vendor record's (a certificate recorded on
    Renewals after onboarding moves ``insurance_expires_on`` only)."""
    vendor = _vendor(vendor)
    profile = profile_of(vendor)
    dates = [d for d in (profile and profile.coi_expires_on, vendor.insurance_expires_on) if d]
    return max(dates) if dates else None


def coi_current(vendor, on: datetime.date | None = None) -> bool:
    on = on or timezone.localdate()
    expires = coi_expires_on(vendor)
    return expires is not None and expires >= on


def required_documents(vendor) -> list[str]:
    """Item keys (``ITEMS``) this vendor must provide, from its kind of work
    and, once known, how it is taxed."""
    vendor = _vendor(vendor)
    profile = profile_of(vendor)
    if mail_service(vendor):  # whatever was chosen for it
        return required_items(VendorType.ONLINE, profile.entity_type if profile else "")
    if profile is None:
        return required_items(VendorType.OTHER)
    return required_items(profile.vendor_type, profile.entity_type)


def mail_service(vendor) -> bool:
    """The print-and-mail service the portal itself added to the vendors when it first sent
    a letter: an online service, like those the board adds as one (#808)."""
    from comms.print_mail import PROVIDER_NAMES, SELF

    names = {name.lower() for key, name in PROVIDER_NAMES.items() if key != SELF}
    return vendor.name.strip().lower() in names


def eligible_for_1099(vendor) -> bool | None:
    profile = profile_of(_vendor(vendor))
    if profile is None:
        return None
    return eligible_for_1099_types(profile.entity_type, profile.vendor_type)


def not_asked(vendor) -> set[str]:
    """The documents an approved vendor's kind of work does not ask for, so
    nothing chases them. A kind of work the board has not approved spares none:
    a vendor older than onboarding has ``approved_at`` without any approval."""
    profile = profile_of(vendor)
    if mail_service(vendor):
        return set(ITEMS) - set(required_documents(vendor))
    if profile is None or profile.approved_at is None:
        return set()
    if not OnboardingRound.objects.filter(
        vendor_id=profile.vendor_id, mode=RoundMode.FULL, status=RoundStatus.APPROVED
    ).exists():
        return set()
    return not_needed([profile])[profile.vendor_id]


COMPANY_WORDS = ("inc", "incorporated", "llc", "llp", "lp", "pllc", "ltd", "limited")
COMPANY_WORDS += ("co", "company", "corp", "corporation")


def _plain_name(name: str) -> str:
    text = re.sub("['\u2019.]", "", (name or "").lower()).replace("&", " and ")
    words = re.findall(r"[a-z0-9]+", text)
    while len(words) > 1 and words[-1] in COMPANY_WORDS:
        words.pop()
    return "".join(words)


def same_name(vendor) -> list[Vendor]:
    """Other vendors that carry this one's name. A recorded conflict of
    interest belongs to one vendor record, so whoever approves should know."""
    plain = _plain_name(vendor.name)
    others = Vendor.objects.exclude(pk=vendor.pk).order_by("name", "pk")
    return [v for v in others if plain and _plain_name(v.name) == plain]


def conflicted_person_ids(vendor_id: int, *, not_recorded_by=None) -> set[int]:
    """Who is named in the vendor's conflict disclosure. ``not_recorded_by``: leave out
    the links that user recorded."""
    latest: dict[int, bool] = {}
    for person_id, removed, recorded_by in (
        VendorConflict.objects.unscoped("conflicted person ids: vendor conflicts")
        .filter(vendor_id=vendor_id)
        .values_list("person_id", "removed", "recorded_by_id")
    ):
        if not_recorded_by is not None and recorded_by == not_recorded_by.pk and not removed:
            continue
        latest[person_id] = removed
    return {p for p, removed in latest.items() if not removed}


def person_conflicted(user, vendor_id) -> bool:
    """D65 hook: ``user``'s Person is linked to the vendor's conflict disclosure."""
    if user is None or user is SYSTEM or not getattr(user, "is_authenticated", False):
        return False
    if not vendor_id:
        return False
    person_id = policy.roles_for(user).person_id
    return person_id is not None and person_id in conflicted_person_ids(vendor_id)


def missing_for_grandfathered(vendor) -> list[str]:
    """What an older vendor never gave the portal (the "complete onboarding" item)."""
    vendor = _vendor(vendor)
    missing = []
    asked = not mail_service(vendor)
    if asked and not vendor.w9_on_file:
        missing.append("W-9")
    if asked and vendor.insurance_expires_on is None:
        missing.append("insurance certificate")
    if not vendor.email:
        missing.append("email address")
    return missing


# --- Tokens -----------------------------------------------------------------------------


def _hash_with(token: str, secret: str) -> str:
    key = hashlib.sha256(b"vendor-onboarding-link\x00" + secret.encode()).digest()
    return hmac.new(key, token.encode(), hashlib.sha256).hexdigest()


def token_hash(token: str) -> str:
    """Keyed hash of a link token (only this is stored)."""
    return _hash_with(token, settings.SECRET_KEY)


def _candidate_hashes(token: str) -> list[str]:
    secrets_ = [settings.SECRET_KEY, *getattr(settings, "SECRET_KEY_FALLBACKS", [])]
    return [_hash_with(token, s) for s in secrets_ if s]


def link_days() -> int:
    from community.rules import rule

    days = rule("vendor.onboarding_link_days") or 14
    return max(1, min(int(days), 60))


def find_open_link(token: str) -> OnboardingLink | None:
    """The link this token opens, if it may still be used. None otherwise
    (unknown, expired, replaced, used): callers answer every case the same."""
    if not token or len(token) > 100 or not re.fullmatch(r"[A-Za-z0-9_-]+", token):
        return None
    link = (
        OnboardingLink.objects.select_related("round")
        .filter(token_hash__in=_candidate_hashes(token))
        .exclude(token_hash="")  # nosec B106 - not a password: unsent links
        .first()
    )
    if link is None or not link_usable(link):
        return None
    return link


def link_usable(link: OnboardingLink) -> bool:
    return (
        link.ended_at is None
        and link.expires_at > timezone.now()
        and link.round.status in VENDOR_EDITABLE_STATES
        and bool(link.token_hash)
    )


def record_open(link: OnboardingLink, request=None) -> None:
    OnboardingLink.objects.filter(pk=link.pk).update(
        opened_count=link.opened_count + 1, last_opened_at=timezone.now()
    )
    record_event(
        "vendor.onboarding_link_opened",
        request=request,
        target=link.round.vendor,
        metadata={"link_id": link.pk},
    )


# --- Board side: invite, links, updates -------------------------------------------------


def _feature_on() -> bool:
    from core.features import enabled

    return enabled(FEATURE)


def _require_key() -> None:
    if not vendor_crypto.configured():
        raise OnboardingError(vendor_crypto.MISSING_TEXT)


def invite_vendor(
    *, name: str, email: str, services: str, vendor_type: str, actor, request=None
) -> Vendor:
    require(actor, "vendor.onboarding_invite")
    _require_key()
    name, email = (name or "").strip(), (email or "").strip().lower()
    if not name or not email:
        raise OnboardingError("A vendor needs a name and an email address for the link.")
    if vendor_type not in VendorType.values:
        raise OnboardingError("Choose the type of work.")
    check_vendor_words({"name": name, "services": services})
    with transaction.atomic():
        vendor = Vendor.objects.create(
            name=name[:200], email=email[:254], services=(services or "")[:200], active=False
        )
        VendorProfile.objects.create(
            vendor=vendor,
            status=ProfileStatus.INVITED,
            vendor_type=vendor_type,
            invited_by=None if actor is SYSTEM else actor,
        )
        rnd = OnboardingRound.objects.create(vendor=vendor, mode=RoundMode.FULL, created_by=actor)
        record_event(
            "vendor.invited",
            actor=_user(actor),
            request=request,
            target=vendor,
            metadata={"round_id": rnd.pk},
        )
        _new_link(rnd, actor=actor, request=request)
    return vendor


def _user(actor):
    return None if actor is SYSTEM else actor


def check_vendor_words(fields: dict, vendor=None) -> None:
    """No tax or account number in what is typed about a vendor, however it is added (#548).
    ``vendor``: one being changed; only what changes is checked."""
    for key, label in (
        ("name", "Name"),
        ("contact_name", "Contact name"),
        ("services", "Services"),
        ("address", "Mailing address"),
    ):
        typed = fields.get(key) or ""
        if vendor is None or typed != getattr(vendor, key):
            check_free_text(label, typed)


def add_vendor_and_invite(*, fields: dict, vendor_type: str, actor, request=None) -> Vendor:
    """ "Add vendor" with "Send the onboarding form" ticked (item 4, D79): the
    vendor is created inactive with its onboarding round and link (the worker
    emails it after commit), and the other details typed on the form are saved
    on it, all or nothing."""
    from operations import services

    with transaction.atomic():
        vendor = invite_vendor(
            name=fields.get("name", ""),
            email=fields.get("email", ""),
            services=fields.get("services", ""),
            vendor_type=vendor_type,
            actor=actor,
            request=request,
        )
        extra = {k: v for k, v in fields.items() if k not in ("name", "email", "services")}
        # Part of adding it, not a later change to where its checks go (D106).
        vendor.address = extra.get("address", "")
        services.save_vendor(
            vendor=vendor,
            actor=actor,
            request=request,
            name=vendor.name,
            email=vendor.email,
            services=vendor.services,
            **extra,
        )
    return vendor


def add_vendor_unapproved(*, fields: dict, vendor_type: str = "", actor, request=None) -> Vendor:
    """Add vendor with "Send the onboarding form" not ticked: on the list, but
    inactive until the board approves it (D-VENDOR-APPROVAL). Its page then
    sends the form, or goes on without one where no document is needed."""
    from operations import services

    if vendor_type and vendor_type not in VendorType.values:
        raise OnboardingError("Choose the type of work.")
    with transaction.atomic():
        vendor = services.save_vendor(  # requires vendor.manage
            vendor=Vendor(active=False), actor=actor, request=request, **fields
        )
        VendorProfile.objects.create(
            vendor=vendor,
            status=ProfileStatus.INVITED,
            vendor_type=vendor_type or VendorType.OTHER,
            invited_by=_user(actor),
        )
    return vendor


def not_sent_yet(vendor) -> bool:
    """Added, but not waiting on the form or the board (never sent, or withdrawn)."""
    profile = profile_of(vendor)
    return (
        profile is not None
        and profile.approved_at is None
        and profile.status == ProfileStatus.INVITED
        and not OnboardingRound.objects.filter(
            vendor_id=profile.vendor_id, status__in=OPEN_ROUND_STATES
        ).exists()
    )


def dropped(vendor) -> bool:
    """Not being added: set aside before the board decided anything on it."""
    profile = profile_of(vendor)
    if profile is None or profile.approved_at or profile.status != ProfileStatus.DECLINED:
        return False
    last = OnboardingRound.objects.filter(vendor_id=profile.vendor_id).order_by("-pk").first()
    # An open one: declined and invited again before 0.173 (SIR-3608).
    return last is None or last.status not in (RoundStatus.DECLINED, *OPEN_ROUND_STATES)


def drop_vendor(vendor, *, actor, request=None) -> None:
    """Not going on with a vendor that waits for nobody: it stays on the list, inactive, and
    leaves "Finish adding". Sending the form, or going on without it, takes it up again."""
    require(actor, "vendor.onboarding_invite")
    with transaction.atomic():
        vendor = Vendor.objects.select_for_update().get(pk=vendor.pk)
        if not not_sent_yet(vendor):
            raise OnboardingError(
                "Only a vendor that is not approved and not waiting on a form or the board can "
                "be set aside."
            )
        VendorProfile.objects.filter(vendor=vendor).update(
            status=ProfileStatus.DECLINED, status_changed_at=timezone.now()
        )
        record_event(
            "vendor.onboarding_dropped", actor=_user(actor), request=request, target=vendor
        )


def add_vendor_without_form(*, fields: dict, vendor_type: str, actor, request=None) -> Vendor:
    """Add a vendor whose kind of work needs no documents: created inactive and
    sent straight to the board for approval, with no email to the vendor."""
    from operations import services

    require(actor, "vendor.onboarding_invite")
    with transaction.atomic():
        vendor = services.save_vendor(
            vendor=Vendor(active=False), actor=actor, request=request, **fields
        )
        VendorProfile.objects.create(
            vendor=vendor,
            status=ProfileStatus.INVITED,
            vendor_type=vendor_type,
            invited_by=_user(actor),
        )
        submit_without_form(vendor, vendor_type=vendor_type, actor=actor, request=request)
    return vendor


def _disclosed(vendor) -> dict:
    """What the vendor said on its earlier forms that still matters when it
    goes to the board without one: a conflict (any form), how it is taxed and
    its latest answer on conflicts."""
    out: dict = {}
    for rnd in OnboardingRound.objects.filter(vendor=vendor, mode=RoundMode.FULL).order_by("id"):
        said = [s.answers or {} for s in rnd.submissions.order_by("number")]
        for answers in (*said, rnd.answers or {}):
            for key in ("entity_type", "entity_other"):
                if answers.get(key):
                    out[key] = answers[key]
            if answers.get("conflict") == "yes" or out.get("conflict") != "yes":
                out["conflict"] = answers.get("conflict") or out.get("conflict", "")
    return {k: v for k, v in out.items() if v}


def _refuse_if_documents(vendor_type: str, entity_type: str = "") -> None:
    required = required_items(vendor_type, entity_type)
    if required:
        raise OnboardingError(
            "This vendor needs documents, so send it the form: "
            + "; ".join(ITEMS[k].label for k in required)
            + "."
        )


def submit_without_form(
    vendor, *, vendor_type: str, address: str = "", actor, request=None
) -> OnboardingRound:
    """Send a vendor to the board without the vendor form (D-VENDOR-NO-FORM),
    only for a kind of work that needs no documents. The approval rule is the
    same as for a submitted form, and whoever does this counts as the sender.
    A form still waiting for the vendor is canceled and its link ends. An older
    vendor's record changes only when the board approves."""
    require(actor, "vendor.onboarding_invite")
    if vendor_type not in VendorType.values:
        raise OnboardingError("Choose the type of work.")
    _refuse_if_documents(vendor_type)
    address = (address or "").strip()[:500]
    check_free_text("Mailing address", address)
    with transaction.atomic():
        # Rounds first, then the vendor: the order approve() takes them in.
        vendor = _vendor(vendor)
        for rnd in OnboardingRound.objects.select_for_update().filter(
            vendor=vendor, status__in=OPEN_ROUND_STATES
        ):
            if rnd.status not in VENDOR_EDITABLE_STATES:
                raise OnboardingError("This vendor is already waiting for the board's review.")
            cancel_round(rnd, actor=actor, request=request)
        vendor = Vendor.objects.select_for_update().get(pk=vendor.pk)
        if OnboardingRound.objects.filter(vendor=vendor, status__in=OPEN_ROUND_STATES).exists():
            raise OnboardingError("This vendor is already waiting for the board's review.")
        profile = profile_of(vendor)
        if profile is not None and profile.approved_at is not None:
            raise OnboardingError("This vendor is already approved.")
        for label, text in (
            ("Name", vendor.name),
            ("Contact name", vendor.contact_name),
            ("Services", vendor.services),
            ("Mailing address", vendor.address),
        ):
            check_free_text(label, text)  # copied into a record nobody can edit
        said = _disclosed(vendor)
        if said.get("conflict") == "yes":
            raise OnboardingError(
                "This vendor disclosed a conflict of interest on its form, so the board reviews "
                "the form itself."
            )
        _refuse_if_documents(vendor_type, said.get("entity_type", ""))
        now = timezone.now()
        if profile is not None:
            VendorProfile.objects.filter(pk=profile.pk).update(
                vendor_type=vendor_type, status=ProfileStatus.SUBMITTED, status_changed_at=now
            )
        elif not vendor.active:
            VendorProfile.objects.create(
                vendor=vendor,
                status=ProfileStatus.SUBMITTED,
                vendor_type=vendor_type,
                coi_expires_on=vendor.insurance_expires_on,
                invited_by=_user(actor),
            )
        rnd = OnboardingRound.objects.create(
            vendor=vendor,
            mode=RoundMode.FULL,
            created_by=actor,
            status=RoundStatus.SUBMITTED,
            status_changed_at=now,
        )
        submission = OnboardingSubmission.objects.create(
            round=rnd,
            number=1,
            answers={
                "without_form": True,
                "vendor_type": vendor_type,
                "legal_name": vendor.name,
                "contact_name": vendor.contact_name,
                "contact_email": vendor.email,
                "contact_phone": vendor.phone,
                "remit_address": vendor.address or address,
                "services": vendor.services,
                **said,
            },
        )
        record_event(
            "vendor.onboarding_without_form",
            actor=_user(actor),
            request=request,
            target=vendor,
            metadata={
                "round_id": rnd.pk,
                "submission_id": submission.pk,
                "vendor_type": vendor_type,
            },
        )
        _tell_board_submitted(rnd, submission)
    return rnd


# What a vendor's record held when it was sent without the form, and its field now.
SENT_AS = (
    ("legal_name", "name is", "name"),
    ("contact_name", "contact name is", "contact_name"),
    ("contact_email", "email address is", "email"),
    ("contact_phone", "phone number is", "phone"),
    ("remit_address", "mailing address is", "address"),
    ("services", "services are", "services"),
)


def changed_since(rnd: OnboardingRound, answers: dict) -> list[tuple[str, str]]:
    """What on the vendor's record is no longer as it was sent, and what it is now."""
    out = []
    for key, words, field in SENT_AS:
        now = (getattr(rnd.vendor, field) or "").strip()
        if now != (answers.get(key) or "").strip() and (now or key != "remit_address"):
            out.append((words, " ".join(now.split()) or "(empty)"))
    return out


def changes_type(profile: VendorProfile | None, vtype: str) -> bool:
    """Whether the approval changes the kind of work of a vendor in use."""
    return bool(profile and profile.approved_at is not None and profile.vendor_type != vtype)


def coverage_gaps(answers: dict) -> tuple[list[str], list[str]]:
    """(limits below the board's minimum, certificates that have expired), in words."""
    from community.rules import rule
    from core.money import format_cents

    low, expired = [], []
    for key, rule_key, label in (
        ("coi_gl_amount_cents", "vendor.min_general_liability_cents", "General liability"),
        ("coi_auto_amount_cents", "vendor.min_auto_liability_cents", "Auto liability"),
    ):
        minimum = rule(rule_key)
        have = answers.get(key)
        if minimum and have and int(have) < minimum:
            low.append(
                f"{label} limit {format_cents(int(have))} is below the board's minimum "
                f"{format_cents(minimum)}."
            )
    today = timezone.localdate()
    for key, label in (
        ("coi_gl_expires", "General liability"),
        ("coi_auto_expires", "Auto liability"),
        ("workers_comp_expires", "Workers' compensation"),
    ):
        d = _date(answers.get(key))
        if d and d < today:
            expired.append(f"{label} certificate has expired ({d:%b %-d, %Y}).")
    return low, expired


def approved_version(rnd: OnboardingRound, *, shown: bool = False) -> str:
    """What an approval is of, for the page that shows it: the submission, the kind of work
    and the vendor's record as it is now (#580). Of a vendor with the form only the name and
    the email address: approving puts the form's answers over the rest.
    ``shown``: of the vendor as ``rnd`` holds it, which is what the page prints; a second
    read could already hold a later change (#622)."""
    submission = latest_submission(rnd)
    vendor = rnd.vendor if shown else Vendor.objects.get(pk=rnd.vendor_id)
    parts = [submission.pk if submission else 0, round_vendor_type(rnd)]
    own = ("name", "email")
    fields = [f for _key, _words, f in SENT_AS] if without_form(submission) else own
    parts += [(getattr(vendor, field) or "").strip() for field in fields]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:16]


def approval_flags(rnd: OnboardingRound, submission: OnboardingSubmission | None) -> list[str]:
    """What the review page warns of, in short, for whoever approves from Decisions:
    no names, addresses or reasons, as the line may go into an email."""
    answers = (submission.answers if submission else None) or {}
    direct = without_form(submission)
    out = []
    if direct and earlier_refusal(rnd):
        out.append("the board returned or declined it before")
    if direct and changed_since(rnd, answers):
        out.append("its details changed since it was sent")
    if rnd.mode == RoundMode.FULL:
        vtype = answers.get("vendor_type") if direct else round_vendor_type(rnd)
        profile = profile_of(rnd.vendor)
        new = dict(VendorType.choices).get(vtype, vtype)
        if profile is None:
            out.append(f"records its type of work as {new}")
        elif changes_type(profile, vtype):
            out.append(
                f"changes its type of work from {profile.get_vendor_type_display()} to {new}"
            )
    if same_name(rnd.vendor):
        out.append("another vendor has this name")
    low, expired = coverage_gaps(answers)
    if low:
        out.append("an insurance limit is below the board's minimum")
    if expired:
        out.append("an insurance certificate has expired")
    from operations import certificate_reader

    return out + certificate_reader.unclear(submission)


def without_form(submission: OnboardingSubmission | None) -> bool:
    """Sent to the board by the association, not filled in by the vendor."""
    return bool(submission is not None and (submission.answers or {}).get("without_form"))


def approved_without_form(vendor) -> bool:
    profile = profile_of(vendor)
    return bool(
        profile and profile.approved_at and (profile.approved_answers or {}).get("without_form")
    )


def remit_address(vendor, profile) -> str:
    """Where its checks go: the address approved with the vendor's form, or for
    a vendor without one the address on its record now."""
    return vendor.address if approved_without_form(vendor) else profile.remit_address


def earlier_refusal(rnd: OnboardingRound) -> OnboardingDecision | None:
    """The newest time the board returned or declined this vendor before
    ``rnd``: whoever approves it without the form should know."""
    return (
        OnboardingDecision.objects.filter(
            submission__round__vendor_id=rnd.vendor_id,
            submission__round__mode=RoundMode.FULL,
            submission__round_id__lt=rnd.pk,
            decision__in=(Decision.RETURN, Decision.DECLINE),
        )
        .order_by("-id")
        .first()
    )


def round_vendor_type(rnd: OnboardingRound) -> str:
    """The kind of work this round is about: the one chosen for it when that
    waits for the board's approval, else the profile's, or for an older vendor
    sent without the form (no profile until approved) the one chosen."""
    chosen = (rnd.answers or {}).get("vendor_type")
    if rnd.mode == RoundMode.FULL and chosen in VendorType.values:
        return chosen
    profile = profile_of(rnd.vendor)
    if profile is not None:
        return profile.vendor_type
    for submission in rnd.submissions.order_by("-number"):
        if without_form(submission):
            return submission.answers.get("vendor_type") or VendorType.OTHER
    return VendorType.OTHER


# Longer than every try of the email task (operations.tasks.LINK_RETRY).
EMAIL_GIVEN_UP = datetime.timedelta(hours=1)


def link_state(rnd: OnboardingRound | None) -> dict | None:
    """What the vendor's page says about the open request's link: sent when,
    expires when, opened how often, or that it expired (so "Resend" is the
    next step). None without an open request."""
    if rnd is None:
        return None
    link = rnd.links.order_by("-created_at", "-id").first()
    if link is None:
        return {"text": "No link yet", "usable": False, "link": None}
    now = timezone.now()
    if link.ended_at is not None or link.expires_at <= now:
        text = "The link has expired" if link.ended_at is None else "The link was replaced or ended"
        return {"text": text, "usable": False, "link": link}
    if link.sent_at is None:
        if mailhold.held_on_purpose(rnd.vendor.email):
            text = "The email is held back by the pre-launch message hold: send it again after it"
            return {"text": text, "usable": False, "link": link}
        if link.created_at < now - EMAIL_GIVEN_UP:
            return {"text": "The email could not be sent", "usable": False, "link": link}
        return {"text": "The email is being sent", "usable": True, "link": link}
    text = f"Link emailed {timezone.localtime(link.sent_at):%b %-d, %Y}"
    if link.opened_count:
        text += f", opened {link.opened_count} time{'s' if link.opened_count != 1 else ''}"
    else:
        text += ", not opened yet"
    return {"text": text, "usable": True, "link": link}


def _new_link(rnd: OnboardingRound, *, actor, request=None) -> OnboardingLink:
    """End any open link of the round and create a new one; the worker mints
    the token and emails it after the transaction commits."""
    now = timezone.now()
    replaced = OnboardingLink.objects.filter(round=rnd, ended_at__isnull=True).update(
        ended_at=now, end_reason=LinkEnd.REPLACED
    )
    link = OnboardingLink.objects.create(
        round=rnd,
        created_by=actor if actor is not SYSTEM else rnd.created_by,
        created_at=now,
        expires_at=now + datetime.timedelta(days=link_days()),
    )
    record_event(
        "vendor.onboarding_link_created",
        actor=_user(actor),
        request=request,
        target=rnd.vendor,
        metadata={"round_id": rnd.pk, "link_id": link.pk, "replaced": replaced},
    )

    def queue():
        from operations.tasks import send_vendor_onboarding_link

        send_vendor_onboarding_link.defer(link_id=link.pk)

    transaction.on_commit(queue)
    return link


def resend_link(rnd: OnboardingRound, *, actor, request=None) -> OnboardingLink:
    require(actor, "vendor.onboarding_invite")
    _require_key()
    with transaction.atomic():
        rnd = OnboardingRound.objects.select_for_update().get(pk=rnd.pk)
        if rnd.status not in VENDOR_EDITABLE_STATES:
            raise OnboardingError("Only a round waiting for the vendor can get a new link.")
        if not rnd.vendor.email:
            raise OnboardingError("Add the vendor's email address first.")
        return _new_link(rnd, actor=actor, request=request)


def _ensure_profile(vendor, actor) -> VendorProfile:
    """The profile an update round needs. An older vendor's profile starts
    active (grandfathered); one still onboarding is refused."""
    profile = profile_of(vendor)
    if profile is None:
        return VendorProfile.objects.create(
            vendor=vendor,
            status=ProfileStatus.ACTIVE,
            vendor_type=VendorType.OTHER,
            approved_at=vendor.created_at,
            w9_received_on=None,
            coi_expires_on=vendor.insurance_expires_on,
            invited_by=_user(actor),
        )
    if profile.approved_at is None:
        raise OnboardingError("This vendor hasn't finished onboarding yet.")
    return profile


def request_update(vendor, *, items: list[str], actor, request=None) -> OnboardingRound:
    """Ask an onboarded (or older) vendor for new documents only: an expired
    certificate, a new W-9 (update mode: the form shows only these items)."""
    require(actor, "vendor.onboarding_invite")
    _require_key()
    items = [i for i in UPDATE_ITEMS if i in set(items or [])]
    if not items:
        raise OnboardingError("Choose what the vendor should update.")
    vendor = _vendor(vendor)
    if not vendor.email:
        raise OnboardingError("Add the vendor's email address first.")
    with transaction.atomic():
        Vendor.objects.select_for_update().filter(pk=vendor.pk).exists()
        if OnboardingRound.objects.filter(vendor=vendor, status__in=OPEN_ROUND_STATES).exists():
            raise OnboardingError(
                "This vendor already has an onboarding request open; finish or cancel it first."
            )
        _ensure_profile(vendor, actor)
        rnd = OnboardingRound.objects.create(
            vendor=vendor, mode=RoundMode.UPDATE, items=items, created_by=_user(actor)
        )
        record_event(
            "vendor.onboarding_update_requested",
            actor=_user(actor),
            request=request,
            target=vendor,
            metadata={"round_id": rnd.pk, "items": ",".join(items)},
        )
        _new_link(rnd, actor=actor, request=request)
    return rnd


def complete_onboarding(vendor, *, vendor_type: str, actor, request=None) -> OnboardingRound:
    """An older vendor (grandfathered) is asked for the full onboarding. It
    stays active meanwhile; the approval fills in what was missing. The type
    of work of a vendor in use decides which documents are asked for, so it
    changes only when the board approves."""
    require(actor, "vendor.onboarding_invite")
    _require_key()
    vendor = _vendor(vendor)
    if vendor_type not in VendorType.values:
        raise OnboardingError("Choose the type of work.")
    if not vendor.email:
        raise OnboardingError("Add the vendor's email address first.")
    with transaction.atomic():
        Vendor.objects.select_for_update().filter(pk=vendor.pk).exists()
        if OnboardingRound.objects.filter(vendor=vendor, status__in=OPEN_ROUND_STATES).exists():
            raise OnboardingError("This vendor already has an onboarding request open.")
        profile = profile_of(vendor)
        waits = vendor.active if profile is None else profile.approved_at is not None
        if waits:
            pass  # kept on the round until the approval
        elif profile is None:
            VendorProfile.objects.create(
                vendor=vendor,
                status=ProfileStatus.INVITED,
                vendor_type=vendor_type,
                coi_expires_on=vendor.insurance_expires_on,
                w9_received_on=None,
                invited_by=_user(actor),
            )
        else:
            changes: dict = {"vendor_type": vendor_type}
            if profile.approved_at is None and profile.status == ProfileStatus.DECLINED:
                changes.update(status=ProfileStatus.INVITED, status_changed_at=timezone.now())
            VendorProfile.objects.filter(pk=profile.pk).update(**changes)
        rnd = OnboardingRound.objects.create(
            vendor=vendor,
            mode=RoundMode.FULL,
            created_by=actor,
            answers={"vendor_type": vendor_type} if waits else {},
        )
        record_event(
            "vendor.invited",
            actor=_user(actor),
            request=request,
            target=vendor,
            metadata={"round_id": rnd.pk},
        )
        _new_link(rnd, actor=actor, request=request)
    return rnd


def cancel_round(rnd: OnboardingRound, *, actor, request=None) -> None:
    require(actor, "vendor.onboarding_invite")
    with transaction.atomic():
        rnd = OnboardingRound.objects.select_for_update().get(pk=rnd.pk)
        if rnd.status not in OPEN_ROUND_STATES:
            raise OnboardingError("This request is already closed.")
        by_portal = actor is SYSTEM
        if by_portal and rnd.status != RoundStatus.DRAFT:
            raise OnboardingError("The vendor just sent this form in.")
        now = timezone.now()
        OnboardingRound.objects.filter(pk=rnd.pk).update(
            status=RoundStatus.CANCELLED, status_changed_at=now, closed_by_portal=by_portal
        )
        OnboardingLink.objects.filter(round=rnd, ended_at__isnull=True).update(
            ended_at=now, end_reason=LinkEnd.CANCELLED
        )
        record_event(
            "vendor.onboarding_cancelled",
            actor=_user(actor),
            request=request,
            target=rnd.vendor,
            metadata={"round_id": rnd.pk},
        )
        # Nothing waits for the board any more (a vendor sent without the form).
        VendorProfile.objects.filter(
            vendor_id=rnd.vendor_id,
            approved_at__isnull=True,
            status__in=(ProfileStatus.SUBMITTED, ProfileStatus.RETURNED),
        ).update(status=ProfileStatus.INVITED, status_changed_at=now)


def narrow_round(rnd: OnboardingRound, items: list[str]) -> None:
    """The portal stops asking for the documents of its own request that arrived
    another way (D-VENDOR-CHASE): ``items`` are the ones still missing."""
    with transaction.atomic():
        rnd = OnboardingRound.objects.select_for_update().get(pk=rnd.pk)
        left = [i for i in rnd.items if i in items]
        if rnd.status != RoundStatus.DRAFT or rnd.created_by_id is not None or not left:
            raise OnboardingError("This request can't be changed now.")
        dropped = len(rnd.items) - len(left)
        OnboardingRound.objects.filter(pk=rnd.pk).update(items=left)
        record_event(
            "vendor.onboarding_narrowed",
            actor=None,
            target=rnd.vendor,
            metadata={"round_id": rnd.pk, "dropped": dropped},
        )


def link_url(token: str) -> str:
    return settings.PORTAL_BASE_URL + reverse("vendor_onboarding_start", args=[token])


def association_name() -> str:
    from community.models import CommunityProfile

    return CommunityProfile.get().legal_name


def _link_token(link: OnboardingLink) -> str:
    """The same 256 bits on every try of this link, so an email that went before its note
    failed still opens the form (#522). Made with the server's key: nothing kept in the
    database is enough to work it out."""
    seed = f"{link.pk}:{link.round_id}:{link.created_at.isoformat()}"
    digest = salted_hmac("vendor-onboarding-link", seed, algorithm="sha256").digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _what_it_asks(link: OnboardingLink) -> tuple[str, str]:
    """(what the vendor should send, "Reminder: " or "") of a request the portal
    made by itself (D-VENDOR-CHASE); blank for a person's, and for one the board sent back."""
    rnd = link.round
    if rnd.created_by_id is not None or rnd.status == RoundStatus.RETURNED:
        return "", ""
    words = []
    if "coi_gl" in rnd.items:
        ends = coi_expires_on(rnd.vendor)
        ended = ends is not None and ends < timezone.localdate()
        words.append(
            "- a new certificate of general liability insurance"
            + (
                f": the one we have {'ran' if ended else 'runs'} out on {ends:%B} {ends.day}, "
                f"{ends.year}"
                if ends
                else ""
            )
        )
    if "w9" in rnd.items:
        words.append("- a signed IRS Form W-9: we have none from you")
    earlier = OnboardingLink.objects.filter(  # one that never went out reminds of nothing
        round=rnd, pk__lt=link.pk, sent_at__isnull=False
    ).exists()
    lead = "This is a reminder. " if earlier else ""
    return f"{lead}What we need:\n" + "\n".join(words) + "\n\n", "Reminder: " if earlier else ""


def send_link_email(link_id: int) -> bool:
    """Worker: mint the token (it never travels through the job queue or the
    database in clear), store its keyed hash and email the link."""
    from django.core.mail import send_mail

    with transaction.atomic():
        link = (
            OnboardingLink.objects.select_for_update()
            .select_related("round__vendor")
            .filter(pk=link_id)
            .first()
        )
        # ``sent_at``, not the hash: after a failed email the next try sends the same link.
        if link is None or link.ended_at is not None or link.sent_at is not None:
            return False
        if link.round.status not in VENDOR_EDITABLE_STATES or not link.round.vendor.email:
            return False
        token = _link_token(link)
        OnboardingLink.objects.filter(pk=link.pk).update(token_hash=token_hash(token))
    name = association_name()
    expires = timezone.localtime(link.expires_at).strftime("%B %-d, %Y")
    update = link.round.mode == RoundMode.UPDATE
    asks, again = _what_it_asks(link)
    body = (
        f"Hello,\n\n{name} asks you to {'update your documents on' if update else 'fill in'} its "
        f"vendor information form.\n\n{asks}"
        f"Open the form here:\n{link_url(token)}\n\n"
        f"The link works until {expires} or until you submit the form, whichever comes "
        f"first. You do not need an account. Please have your documents ready as PDF files "
        f"(for example your Form W-9 and your certificate of insurance).\n\n"
        f"Never send a tax ID number or bank details by email: upload your W-9 on the form. "
        f"The association pays vendors by check only.\n\n"
        f"You received this email because {name} has you on its list of vendors. If you have "
        f"any questions, reply to this email or contact the association's board."
    )
    email = link.round.vendor.email
    if not send_mail(f"{again}Vendor information form: {name}", body, None, [email]):
        if mailhold.held_on_purpose(email):
            return False  # the vendor's page says so (``link_state``)
        raise OnboardingError("The email went to nobody.")  # the queue tries again
    return _note_link_sent(link_id)


def _note_link_sent(link_id: int) -> bool:
    with transaction.atomic():
        link = OnboardingLink.objects.select_for_update().get(pk=link_id)
        if link.sent_at is not None:
            return False
        OnboardingLink.objects.filter(pk=link.pk).update(sent_at=timezone.now())
        record_event(
            "vendor.onboarding_link_sent", target=link.round.vendor, metadata={"link_id": link.pk}
        )
    return True


# --- The vendor's side ------------------------------------------------------------------

_TIN_PATTERNS = (
    re.compile(r"(?<![\d-])\d{3}-\d{2}-\d{4}(?![\d-])"),
    re.compile(r"(?<![\d-])\d{2}-\d{7}(?![\d-])"),
    re.compile(r"(?<![\d-])\d{3}\s\d{2}\s\d{4}(?![\d])"),
    re.compile(r"(?<![\d-])\d{9}(?![\d-])"),
)
_ACCOUNT_NUMBER = re.compile(r"\d{10,}")


def looks_like_tin(text: str) -> bool:
    return any(p.search(text or "") for p in _TIN_PATTERNS)


def check_free_text(label: str, text: str, *, phone: bool = False) -> None:
    if looks_like_tin(text):
        raise OnboardingError(
            f"{label}: please don't type tax ID numbers on this form; they belong only on "
            "your W-9 upload."
        )
    if not phone and _ACCOUNT_NUMBER.search((text or "").replace(" ", "").replace("-", "")):
        raise OnboardingError(
            f"{label}: please don't type bank or account numbers; the association pays by check."
        )


def round_items(rnd: OnboardingRound, entity_type: str | None = None) -> list[str]:
    """The items this round asks for: an update's named items, else the
    vendor type's requirements (and the W-9 when 1099-eligible)."""
    if rnd.mode == RoundMode.UPDATE:
        return list(rnd.items)
    vtype = round_vendor_type(rnd)
    if entity_type is None:
        entity_type = (rnd.answers or {}).get("entity_type", "")
    return required_items(vtype, entity_type or "")


def optional_items(rnd: OnboardingRound) -> list[str]:
    """Items a full onboarding offers though not required (auto insurance for
    work without vehicles, a licence copy...)."""
    if rnd.mode == RoundMode.UPDATE:
        return []
    required = set(round_items(rnd))
    return [k for k in ITEMS if k not in required]


TEXT_FIELDS = {
    "legal_name": 200,
    "dba": 200,
    "entity_other": 100,
    "contact_name": 120,
    "contact_phone": 40,
    "remit_address": 500,
    "services": 300,
    "coi_gl_carrier": 120,
    "coi_auto_carrier": 120,
    "workers_comp_carrier": 120,
    "hic_registration": 20,
    "licence_text": 500,
    "conflict_details": 1000,
}
# Fields kept as typed in the draft; validated on save and again on submit.
SNAPSHOT_FIELDS = (
    *TEXT_FIELDS,
    "entity_type",
    "contact_email",
    "coi_gl_amount_cents",
    "coi_gl_expires",
    "coi_auto_amount_cents",
    "coi_auto_expires",
    "workers_comp_mode",
    "workers_comp_expires",
    "w9_revision_confirmed",
    "tin_type",
    "tin_last4",
    "conflict",
    "terms_accepted",
    "terms_version",
)
# The W-9 round asks for these with the upload (vendor tax forms, 0.55): who
# the W-9 names and how it is taxed, and only the last four digits of the
# number (never the whole number).
W9_FIELDS = ("legal_name", "dba", "entity_type", "entity_other", "tin_type", "tin_last4")
_LAST4 = re.compile(r"\d{4}")


def clean_last4(value) -> str:
    """Exactly four digits, or blank. Anything longer is refused, never kept
    (it may be a whole taxpayer number)."""
    text = re.sub(r"[\s-]", "", str(value or ""))
    if text and not _LAST4.fullmatch(text):
        raise OnboardingError(
            "Enter only the last 4 digits of the number on your W-9, never the whole number."
        )
    return text


def masked_tin(tin_type: str, last4: str) -> str:
    """The number as the board sees it: its kind and last four digits only."""
    if not last4:
        return ""
    if tin_type == TinType.EIN:
        return f"EIN ••-•••{last4}"
    if tin_type == TinType.SSN:
        return f"SSN •••-••-{last4}"
    return f"••••• {last4}"


def masked_tin_for(vendor, user) -> str:
    """The vendor's masked number for a reader who may open W-9s (board
    only, ``vendor.w9_view``); blank for anyone else."""
    if not policy.can(user, "vendor.w9_view"):
        return ""
    profile = profile_of(vendor)
    if profile is None:
        return ""
    return masked_tin(profile.tin_type, profile.tin_last4)


def save_answers(rnd: OnboardingRound, data: dict) -> OnboardingRound:
    """Store the vendor's draft (the form already parsed and validated each
    field). No actor: the vendor's session was checked by the view."""
    clean: dict = {}
    for key in SNAPSHOT_FIELDS:
        if key not in data:
            continue
        value = data[key]
        if key in TEXT_FIELDS:
            value = (value or "").strip()[: TEXT_FIELDS[key]]
            check_free_text(_label(key), value, phone=key == "contact_phone")
            if key == "contact_phone" and value:
                from core import phones

                try:
                    value = phones.normalize(value)
                except phones.PhoneError as exc:
                    raise OnboardingError(str(exc)) from exc
        elif key == "tin_last4":
            value = clean_last4(value)
        elif isinstance(value, datetime.date):
            value = value.isoformat()
        clean[key] = value
    if clean.get("entity_type") and clean["entity_type"] not in EntityType.values:
        raise OnboardingError("Choose how the business is taxed.")
    if clean.get("tin_type") and clean["tin_type"] not in TinType.values:
        raise OnboardingError("Choose the type of number on your W-9.")
    with transaction.atomic():
        rnd = OnboardingRound.objects.select_for_update().get(pk=rnd.pk)
        if rnd.status not in VENDOR_EDITABLE_STATES:
            raise OnboardingError("This form has already been submitted.")
        answers = dict(rnd.answers or {})
        answers.update(clean)
        OnboardingRound.objects.filter(pk=rnd.pk).update(answers=answers)
        rnd.answers = answers
    return rnd


LABELS = {
    "legal_name": "Legal name",
    "dba": "Doing business as",
    "entity_other": "Other entity type",
    "contact_name": "Contact name",
    "contact_phone": "Contact phone",
    "remit_address": "Remit-to address",
    "services": "Services",
    "coi_gl_carrier": "General liability insurer",
    "coi_auto_carrier": "Auto liability insurer",
    "workers_comp_carrier": "Workers' compensation insurer",
    "hic_registration": "Home Improvement Contractor registration",
    "licence_text": "Licenses",
    "conflict_details": "Conflict of interest details",
}


def _label(key: str) -> str:
    return LABELS.get(key, key)


def current_files(rnd: OnboardingRound) -> dict[str, VendorFile]:
    """Newest upload of each kind in the round."""
    out: dict[str, VendorFile] = {}
    for f in VendorFile.objects.filter(round=rnd).order_by("uploaded_at", "id"):
        out[f.kind] = f
    return out


def latest_scan(f: VendorFile) -> str:
    scan = f.scans.first()
    return scan.result if scan else f.scan_result


def upload_file(rnd: OnboardingRound, kind: str, uploaded, *, request=None) -> VendorFile:
    """Check (PDF only, by content), scan and encrypt one vendor upload. The
    view already stopped anything over MAX_FILE_BYTES before buffering."""
    from documents.models import ScanResult
    from documents.scanning import detail_of, scan
    from documents.validation import UploadRejected, check_upload, safe_filename

    _require_key()
    if kind not in FILE_KINDS:
        raise OnboardingError("Unknown document.")
    item = FILE_KINDS[kind]
    if item not in set(round_items(rnd)) | set(optional_items(rnd)):
        raise OnboardingError("This document isn't asked for on this form.")
    if uploaded is None:
        raise OnboardingError("Choose a PDF file.")
    if uploaded.size > MAX_FILE_BYTES:
        raise OnboardingError(f"Files must be {MAX_FILE_BYTES // (1024 * 1024)} MB or smaller.")
    try:
        filetype = check_upload(uploaded, allowed={"pdf"})
    except UploadRejected as exc:
        raise OnboardingError(str(exc)) from exc
    uploaded.seek(0)
    plaintext = uploaded.read()
    uploaded.seek(0)
    outcome = scan(uploaded)
    result = outcome[0]
    if result == ScanResult.INFECTED:
        raise OnboardingError("The file was flagged by the malware scanner and was not stored.")
    from django.core.files.base import ContentFile

    vf = VendorFile(
        round=rnd,
        kind=kind,
        original_filename=safe_filename(uploaded.name, filetype.ext),
        content_type=filetype.content_type,
        size=len(plaintext),
        sha256=hashlib.sha256(plaintext).hexdigest(),
        scan_result=result,
        scan_detail=detail_of(outcome),
    )
    import uuid

    vf.storage_name = uuid.uuid4().hex
    blob = vendor_crypto.encrypt(plaintext, vf.storage_name)
    del plaintext
    with transaction.atomic():
        rnd = OnboardingRound.objects.select_for_update().get(pk=rnd.pk)
        if rnd.status not in VENDOR_EDITABLE_STATES:
            raise OnboardingError("This form has already been submitted.")
        if VendorFile.objects.filter(round=rnd).count() >= MAX_FILES_PER_ROUND:
            raise OnboardingError(
                "This form already holds the most files it can take. Ask the association "
                "for a new link if you need to start again."
            )
        vf.file.save("upload", ContentFile(blob), save=False)
        vf.save()
        record_event(
            "vendor.onboarding_file_uploaded",
            request=request,
            target=rnd.vendor,
            metadata={"round_id": rnd.pk, "file_id": vf.pk, "kind": kind, "scan": result},
        )
        if result == ScanResult.ERROR:

            def queue():
                from operations.tasks import rescan_vendor_file

                rescan_vendor_file.configure(schedule_in={"seconds": 120}).defer(file_id=vf.pk)

            transaction.on_commit(queue)
    return vf


def rescan(file_id: int) -> str:
    """Worker: scan a stored vendor file again (decrypted in memory only)."""
    import io

    from documents.models import ScanResult
    from documents.scanning import detail_of, scan

    vf = VendorFile.objects.filter(pk=file_id).first()
    if vf is None or file_id in _disposed_file_ids():
        return "gone"
    if latest_scan(vf) in (ScanResult.CLEAN, ScanResult.INFECTED):
        return "done"
    if not vendor_crypto.configured():
        return "no key"
    with vf.file.open("rb") as fh:
        plaintext = vendor_crypto.decrypt(fh.read(), vf.storage_name)
    outcome = scan(io.BytesIO(plaintext))
    VendorFileScan.objects.create(
        file=vf, result=outcome[0], scanner=outcome[1][:50], detail=detail_of(outcome)
    )
    return outcome[0]


def _missing(rnd: OnboardingRound) -> list[str]:
    a = rnd.answers or {}
    files = current_files(rnd)
    problems = []
    if rnd.mode == RoundMode.FULL:
        for key, label in (
            ("legal_name", "your legal name"),
            ("entity_type", "how the business is taxed"),
            ("contact_name", "a contact name"),
            ("contact_email", "a contact email"),
            ("remit_address", "the address checks go to"),
            ("services", "the services you provide"),
        ):
            if not a.get(key):
                problems.append(f"Enter {label}.")
        if a.get("entity_type") == EntityType.OTHER and not a.get("entity_other"):
            problems.append("Say what type of entity the business is.")
        if a.get("conflict") not in ("yes", "no"):
            problems.append("Answer the conflict of interest question.")
        if a.get("conflict") == "yes" and not a.get("conflict_details"):
            problems.append("Describe the relationship you disclosed.")
        if not a.get("terms_accepted"):
            problems.append("Accept the association's vendor terms.")
    for key in round_items(rnd):
        item = ITEMS[key]
        if item.file_kind and item.file_required and item.file_kind not in files:
            problems.append(f"Upload: {item.label}.")
        if key == "w9" and not a.get("w9_revision_confirmed"):
            problems.append(
                f"Confirm your W-9 is the current IRS revision ({CURRENT_W9_REVISION})."
            )
        if key == "w9":
            if rnd.mode == RoundMode.UPDATE:
                if not a.get("legal_name"):
                    problems.append("Enter the name on the W-9 (line 1).")
                if not a.get("entity_type"):
                    problems.append("Choose the tax classification on the W-9.")
            if a.get("tin_type") not in TinType.values:
                problems.append("Say whether the W-9 gives an SSN or an EIN.")
            if not _LAST4.fullmatch(a.get("tin_last4") or ""):
                problems.append("Enter the last 4 digits of the number on the W-9.")
        if key in ("coi_gl", "coi_auto") and not (
            a.get(f"{key}_carrier") and a.get(f"{key}_amount_cents") and a.get(f"{key}_expires")
        ):
            problems.append(f"{item.label}: enter the insurer, the limit and the expiry date.")
        if key == "workers_comp":
            mode = a.get("workers_comp_mode")
            if mode not in ("certificate", "exempt"):
                problems.append("Say whether you carry workers' compensation or are exempt.")
            elif mode == "certificate" and not (
                a.get("workers_comp_carrier") and a.get("workers_comp_expires")
            ):
                problems.append("Workers' compensation: enter the insurer and expiry date.")
        if key == "hic_registration" and not re.fullmatch(
            r"PA\d{6}", (a.get("hic_registration") or "").upper().replace(" ", "")
        ):
            problems.append(
                "Enter your PA Home Improvement Contractor registration (PA + 6 digits)."
            )
        if key == "licence" and not a.get("licence_text"):
            problems.append("Enter your license or registration numbers.")
    return problems


def missing(rnd: OnboardingRound) -> list[str]:
    return _missing(rnd)


def current_terms() -> tuple[int, str]:
    terms = VendorTerms.objects.order_by("-version").first()
    if terms is None:
        return 0, DEFAULT_TERMS
    return terms.version, terms.text


def submit(rnd: OnboardingRound, *, request=None) -> OnboardingSubmission:
    """The vendor submits: the round locks, a frozen snapshot is kept, the
    link is used up and the board is told."""
    with transaction.atomic():
        rnd = OnboardingRound.objects.select_for_update().get(pk=rnd.pk)
        if rnd.status not in VENDOR_EDITABLE_STATES:
            raise OnboardingError("This form has already been submitted.")
        problems = _missing(rnd)
        if problems:
            raise OnboardingError(" ".join(problems))
        version, text = current_terms()
        answers = dict(rnd.answers or {})
        if rnd.mode == RoundMode.FULL and int(answers.get("terms_version", -1)) != version:
            raise OnboardingError(
                "The association changed its vendor terms while you were filling in the "
                "form. Please read them again and check the box."
            )
        files = current_files(rnd)
        wanted = {ITEMS[k].file_kind for k in round_items(rnd) + optional_items(rnd)}
        snapshot_files = [
            {"id": f.pk, "kind": f.kind, "sha256": f.sha256, "size": f.size}
            for kind, f in sorted(files.items())
            if kind in wanted
        ]
        number = (rnd.submissions.aggregate(n=Max("number"))["n"] or 0) + 1
        submission = OnboardingSubmission.objects.create(
            round=rnd,
            number=number,
            answers=answers,
            files=snapshot_files,
            terms_version=version,
            terms_sha256=hashlib.sha256(text.encode()).hexdigest()
            if rnd.mode == RoundMode.FULL
            else "",
        )
        now = timezone.now()
        OnboardingRound.objects.filter(pk=rnd.pk).update(
            status=RoundStatus.SUBMITTED, status_changed_at=now
        )
        OnboardingLink.objects.filter(round=rnd, ended_at__isnull=True).update(
            ended_at=now, end_reason=LinkEnd.SUBMITTED
        )
        profile = profile_of(rnd.vendor)
        if profile is not None and profile.approved_at is None:
            VendorProfile.objects.filter(pk=profile.pk).update(
                status=ProfileStatus.SUBMITTED, status_changed_at=now
            )
        record_event(
            "vendor.onboarding_submitted",
            request=request,
            target=rnd.vendor,
            metadata={"round_id": rnd.pk, "submission_id": submission.pk},
        )
        from operations import certificate_reader

        if certificate_reader.reads(rnd):
            # The portal reads it first; the board hears only of an unclear one.
            from operations.tasks import read_vendor_certificate

            def read_it():
                try:
                    read_vendor_certificate.defer(submission_id=submission.pk)
                except Exception as exc:  # nobody will read it: the board decides, as always
                    logger.warning(
                        "operations.certificate_not_queued", extra={"exc_type": type(exc).__name__}
                    )
                    _tell_board_submitted(rnd, submission)

            transaction.on_commit(read_it)
        else:
            _tell_board_submitted(rnd, submission)
    return submission


def _approvers_words() -> str:
    """ "one board member needs to approve it", "two board members need to
    approve it": the approval rule's count (D181), never a fixed two (0.88.0)."""
    n = approvals_needed()
    if n <= 1:
        return "a board member needs to approve it"
    words = {2: "two", 3: "three"}.get(n, str(n))
    return f"{words} board members need to approve it"


def _tell_board_submitted(rnd, submission) -> None:
    from comms.notify import send_now
    from community.services import board_emails
    from core.text import single_line

    url = settings.PORTAL_BASE_URL + reverse("vendor_onboarding_review", args=[rnd.pk])
    name = single_line(rnd.vendor.name)
    if without_form(submission):
        if earlier_refusal(rnd):
            how = (
                f"The board returned or declined {name} before. It has now been "
                f"sent for approval without the form, as a type of work that needs no documents."
            )
        elif OnboardingRound.objects.filter(
            vendor=rnd.vendor, pk__lt=rnd.pk, links__isnull=False
        ).exists():
            how = (
                f"{name} was sent the vendor form before. Its type of work needs no documents, "
                f"so it goes on without the form."
            )
        else:
            how = (
                f"{name} was added as a vendor. Its type of work needs no documents, so it was "
                f"not sent the vendor form."
            )
        send_now(
            board_emails(),
            subject=f"{name} is waiting for approval as a vendor"[:200],
            body=(
                f"{how} To finish, {_approvers_words()}.\n\n"
                f"What to do: check that the type of work is right, then approve or decline "
                f"it:\n{url}\n"
            ),
            board=True,
            area="Vendors",
        )
        return
    send_now(
        board_emails(),
        subject=f"{name} sent in its vendor form for your review"[:200],
        body=(
            f"{name} has sent in its vendor form. It is not active yet: {_approvers_words()} "
            "first.\n\n"
            "What to do: review the form, then approve it, send it back to the vendor for "
            f"changes, or decline it:\n{url}\n"
        ),
        board=True,
        area="Vendors",
    )


# --- Board review ------------------------------------------------------------------------


def latest_submission(rnd: OnboardingRound) -> OnboardingSubmission | None:
    return rnd.submissions.order_by("-number").first()


def approvers(submission: OnboardingSubmission) -> set[int]:
    """Who approved it as it stands now: an approval of an earlier version of the vendor's
    record doesn't count, and that member may approve again (#606)."""
    given = submission.decisions.filter(decision=Decision.APPROVE)
    if submission.round.status == RoundStatus.SUBMITTED and given.exclude(version="").exists():
        given = given.filter(version__in=["", approved_version(submission.round)])
    return set(given.values_list("decided_by_id", flat=True))


def added_by(rnd: OnboardingRound, user) -> bool:
    """``user`` put this vendor on the list and it was never approved: they started it as much
    as whoever sent it on (0.172.2 review SIR-003)."""
    if rnd.mode != RoundMode.FULL:
        return False
    profile = profile_of(rnd.vendor_id)
    return bool(profile and profile.approved_at is None and profile.invited_by_id == user.pk)


def _enough_others(
    rnd: OnboardingRound, user, *, own_links: bool = False, less: frozenset | set = frozenset()
) -> bool:
    """Enough board members can approve without ``user``, the sender and anyone named in the
    vendor's disclosure. On a small board the one who added it must be able to (SIR-3607).
    A conflict only ``user`` recorded doesn't count, or they could rule the others out and
    approve alone (#558); ``own_links`` counts it. ``less``: the ids of users held back as
    ``user`` is, so that two of them never wait for each other."""
    from accounts import suspension
    from community.models import Person
    from core.policy_mfa import people_with_mfa
    from core.scoping import system_access

    able = policy.people_able_to("vendor.onboarding_approve")
    enrolled = people_with_mfa()  # a member who can't sign in for it yet doesn't count
    if enrolled is not None:
        able &= enrolled
    able -= conflicted_person_ids(rnd.vendor_id, not_recorded_by=None if own_links else user)
    with system_access("vendor approval: members whose login is on"):  # a suspended one can't
        rows = Person.objects.filter(pk__in=able, user__isnull=False)
        logins = {p.user_id: (p.pk, p.user.is_active) for p in rows.select_related("user")}
    off = suspension.states_for([uid for uid, (_pk, on) in logins.items() if not on])
    # One that ``user`` alone suspended still counts, or they could shut the others out and
    # approve alone (#560); once a second member confirmed it, or agreed to remove the
    # login for good, it doesn't (#590).
    able = {
        pk
        for uid, (pk, on) in logins.items()
        if uid not in less
        and (
            on
            or (
                off[uid].suspension
                and off[uid].suspension.by_id == user.pk
                and not off[uid].confirmation
                and not off[uid].removed
            )
        )
    }
    starters = {policy.roles_for(u).person_id for u in (user, rnd.created_by) if u is not None}
    return len(able - starters) >= approvals_needed()


def started_by(rnd: OnboardingRound, user) -> bool:
    """``user`` sent this round, or added the vendor it is for, or changed where the portal's
    own request went, and others can approve it."""
    if rnd.created_by_id == user.pk:
        return True
    redirected = _redirected_by(rnd) if rnd.created_by_id is None else set()
    return (added_by(rnd, user) or user.pk in redirected) and _enough_others(
        rnd, user, less=redirected
    )


def _redirected_by(rnd: OnboardingRound) -> set[int]:
    """Who changed the vendor's name, address or email since shortly before this request: the
    answer may be from an address of theirs (D-VENDOR-CHASE)."""
    from audit.models import AuditEvent
    from community.rules import rule

    since = rnd.created_at - datetime.timedelta(days=rule("anomaly.payee_change_days"))
    return set(
        AuditEvent.objects.filter(
            action="vendor.saved",
            target_type="operations.vendor",
            target_id=str(rnd.vendor_id),
            actor__isnull=False,
            metadata__payee_changed=True,
            occurred_at__gte=since,
        ).values_list("actor_id", flat=True)
    )


def _own_part(rnd: OnboardingRound, user, what: str = "vendor") -> str:
    """Why ``started_by`` counts somebody who didn't send the round."""
    if rnd.created_by_id is None and not added_by(rnd, user):
        return "You changed this vendor's name, address or email lately"
    return f"You added this {what}"


def approval_refusal(
    rnd: OnboardingRound, actor, request=None, *, shown: bool = False
) -> str | None:
    """Why ``actor`` may not approve, or None. ``shown``: for the page, where
    somebody who only lacks the fresh check still gets the button. In
    initial setup mode (D112) a board member with a fresh second factor
    completes it alone, even after sending the link (its approval rule's
    fallbacks, D181)."""
    from core import approval_rules

    if actor is SYSTEM:
        return None
    if not policy.can(actor, "vendor.onboarding_approve"):
        return "Only board members approve vendors."
    if (
        approval_rules.needs_second(RULE)
        and started_by(rnd, actor)
        and not (
            approval_rules.could_fall_back(RULE, actor, started_at=rnd.created_at)
            if shown
            else approval_rules.fallback(RULE, actor, request, started_at=rnd.created_at)
        )
    ):
        who = (
            "two other board members approve"
            if approvals_needed() > 1
            else "another board member approves"
        )
        did = (
            _own_part(rnd, actor)
            if rnd.created_by_id != actor.pk
            else "You sent this vendor for approval"
            if without_form(latest_submission(rnd))
            else "You sent this vendor its onboarding link"
        )
        why = f"{did}; {who} it."
        if rnd.created_by_id != actor.pk and not _enough_others(rnd, actor, own_links=True):
            why += (
                " A conflict only you recorded doesn't change that: the board member it names, "
                "or another one, records it too."
            )
        return approval_rules.refusal(RULE, why, started_at=rnd.created_at, actor=actor)
    if person_conflicted(actor, rnd.vendor_id):
        return (
            "You are named in this vendor's conflict-of-interest disclosure: other board "
            "members decide."
        )
    submission = latest_submission(rnd)
    if submission is not None and actor.pk in approvers(submission):
        return approval_rules.refusal(
            RULE,
            "You have approved this submission; a different board member gives the second "
            "approval.",
        )
    return None


def check_address_change(vendor, address: str, *, actor, request=None) -> None:
    """Where a vendor's checks go is never changed by someone named in its
    conflict disclosure (D65), and holds no tax or account number."""
    _refuse_conflicted_on(actor, vendor, request)
    check_free_text("Mailing address", address)


def _refuse_conflicted(actor, rnd, request) -> None:
    _refuse_conflicted_on(actor, rnd.vendor, request)


def _refuse_conflicted_on(actor, vendor, request) -> None:
    if actor is not SYSTEM and person_conflicted(actor, vendor.pk):
        from core import conflicts

        conflicts.audit_refusal(actor, vendor, area="vendor onboarding", request=request)
        raise OnboardingError(
            "You are named in this vendor's conflict-of-interest disclosure: other board "
            "members decide."
        )


def approve(
    rnd: OnboardingRound, *, actor, note: str = "", request=None, seen: str | None = None
) -> OnboardingRound:
    """One board member's approval. ``seen``: the ``approved_version`` on the page they
    decided on; empty from a page opened before it was sent along, which is refused (#606)."""
    submission = latest_submission(rnd)
    require(
        actor,
        "vendor.onboarding_approve",
        matter=rnd,
        second=bool(submission is not None and approvers(submission) - {actor.pk}),
        request=request,
    )
    _refuse_conflicted(actor, rnd, request)
    with transaction.atomic():
        rnd = OnboardingRound.objects.select_for_update().get(pk=rnd.pk)
        if rnd.status != RoundStatus.SUBMITTED:
            raise OnboardingError("Only a submitted onboarding can be approved.")
        Vendor.objects.select_for_update().get(pk=rnd.vendor_id)  # its record stands still
        version = approved_version(rnd)
        if seen is not None and seen != version:
            raise OnboardingError(
                "The vendor's record changed after this page opened: read it again, then decide."
            )
        problem = approval_refusal(rnd, actor, request)
        if problem:
            raise OnboardingError(problem)
        submission = latest_submission(rnd)
        direct = without_form(submission)
        if direct:  # the board may have asked for a document since it was sent
            _refuse_if_documents(round_vendor_type(rnd), submission.answers.get("entity_type", ""))
        from core import approval_rules

        alone = approval_rules.fallback(RULE, actor, request, started_at=rnd.created_at)
        started = started_by(rnd, actor)  # before _activate marks the vendor approved
        # The row set to one board member: the one who sent the link approves
        # alone, with a fresh check, recorded by name and emailed (B4).
        by_rule = approval_rules.starter_alone(
            RULE,
            actor,
            request,
            is_starter=started and not alone,
            started_at=rnd.created_at,
            error=OnboardingError,
            words=f"{_own_part(rnd, actor)}; another board member approves it."
            if rnd.created_by_id != actor.pk
            else "You sent this vendor for approval; another board member approves it."
            if direct
            else "You sent this vendor its onboarding link; another board member approves it.",
        )
        try:
            with transaction.atomic():
                OnboardingDecision.objects.create(
                    submission=submission,
                    decision=Decision.APPROVE,
                    decided_by=actor,
                    reason=(note or "")[:2000],
                    version=version,
                )
        except IntegrityError as exc:
            raise OnboardingError("You have already approved this submission.") from exc
        have = len(approvers(submission))
        record_event(
            "vendor.onboarding_decided",
            actor=actor,
            request=request,
            target=rnd.vendor,
            metadata={
                "submission_id": submission.pk,
                "decision": Decision.APPROVE,
                "have": have,
                "need": approvals_needed(),
            },
        )
        if have >= approvals_needed() or alone:
            if have < approvals_needed() or (started and approval_rules.needs_second(RULE)):
                approval_rules.record_alone(
                    RULE, actor, request, "vendor.onboarding_approve", rnd, basis=alone or None
                )
            elif by_rule:
                approval_rules.record_alone(
                    RULE, actor, request, "vendor.onboarding_approve", rnd, basis=by_rule
                )
            _activate(rnd, submission, request=request)
            rnd.refresh_from_db()
    return rnd


def accept_certificate(submission: OnboardingSubmission, approval) -> None:
    """The portal accepts a clear insurance certificate under the board's standing
    approval ``approval`` (D-VENDOR-CHASE): the caller read and compared it
    (``operations.certificate_reader``). Only an update round of that one document."""
    from operations import certificate_reader, standing

    with transaction.atomic():
        rnd = OnboardingRound.objects.select_for_update().get(pk=submission.round_id)
        Vendor.objects.select_for_update().get(pk=rnd.vendor_id)  # its address stays as it is
        if (
            rnd.status != RoundStatus.SUBMITTED
            or latest_submission(rnd) != submission
            or submission.decisions.exists()
            or _redirected_by(rnd)
            or certificate_reader.reads(rnd) is None
            or not standing.hold(standing.state(approval))
            or not is_active(rnd.vendor_id)
        ):
            raise OnboardingError("This form is no longer waiting for the portal.")
        OnboardingDecision.objects.create(
            submission=submission,
            decision=Decision.APPROVE,
            standing=approval,
            version=approved_version(rnd),
        )
        record_event(
            "vendor.onboarding_decided",
            actor=None,
            target=rnd.vendor,
            metadata={
                "submission_id": submission.pk,
                "decision": Decision.APPROVE,
                "standing_id": approval.pk,
            },
        )
        _activate(rnd, submission)


def _date(value) -> datetime.date | None:
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(str(value))
    except ValueError:
        return None


def _activate(rnd, submission, *, request=None) -> None:
    now = timezone.now()
    a = submission.answers or {}
    vendor = Vendor.objects.select_for_update().get(pk=rnd.vendor_id)
    direct = without_form(submission)
    if direct:
        # The association's own copy, not the vendor's word: what is on the
        # vendor record now stands, and an address fills only an empty one.
        a = {k: a.get(k, "") for k in ("entity_type", "entity_other", "conflict", "remit_address")}
        a["without_form"] = True
        a["remit_address"] = vendor.address or a["remit_address"]
    if profile_of(vendor) is None:  # an older vendor sent without the form
        VendorProfile.objects.create(
            vendor=vendor,
            status=ProfileStatus.ACTIVE,
            vendor_type=round_vendor_type(rnd),
            approved_at=vendor.created_at if vendor.active else None,
            coi_expires_on=vendor.insurance_expires_on,
            invited_by=rnd.created_by,
        )
    profile = VendorProfile.objects.select_for_update().get(vendor=vendor)
    files = {f["kind"]: f["id"] for f in submission.files}
    items = set(round_items(rnd)) | set(optional_items(rnd))
    changes: dict = {"status": ProfileStatus.ACTIVE, "status_changed_at": now}
    if rnd.mode == RoundMode.FULL:
        changes.update(
            vendor_type=round_vendor_type(rnd),
            legal_name=a.get("legal_name", ""),
            dba=a.get("dba", ""),
            entity_type=a.get("entity_type", ""),
            remit_address=a.get("remit_address", ""),
            conflict_disclosed=a.get("conflict") == "yes",
            approved_answers=a,
        )
        if profile.approved_at is None:
            changes["approved_at"] = now
    else:
        merged = dict(profile.approved_answers or {})
        merged.update(a)
        changes["approved_answers"] = merged
    if "w9" in files:
        changes.update(
            w9_file_id=files["w9"],
            w9_received_on=timezone.localdate(submission.submitted_at),
            w9_revision=CURRENT_W9_REVISION,
            tin_type=a.get("tin_type", "") if a.get("tin_type") in TinType.values else "",
            tin_last4=a.get("tin_last4", "") if _LAST4.fullmatch(a.get("tin_last4") or "") else "",
        )
        if rnd.mode == RoundMode.UPDATE:
            # A new W-9 says who the vendor is and how it is taxed now.
            for field in ("legal_name", "dba", "entity_type"):
                if a.get(field) or field == "dba":
                    changes[field] = a.get(field, "")
    if "coi_gl" in items and _date(a.get("coi_gl_expires")):
        changes["coi_expires_on"] = _date(a.get("coi_gl_expires"))
    if a.get("hic_registration"):
        changes["hic_registration"] = a["hic_registration"].upper().replace(" ", "")[:40]
    if a.get("licence_text"):
        changes["licences"] = a["licence_text"]
    VendorProfile.objects.filter(pk=profile.pk).update(**changes)
    vendor_changes: dict = {"active": True}
    if "w9" in files:
        vendor_changes["w9_on_file"] = True
    if changes.get("coi_expires_on"):
        vendor_changes["insurance_expires_on"] = changes["coi_expires_on"]
    if rnd.mode == RoundMode.FULL:
        if a.get("contact_name"):
            vendor_changes["contact_name"] = a["contact_name"][:120]
        if a.get("contact_phone"):
            vendor_changes["phone"] = a["contact_phone"][:40]
        if a.get("remit_address"):
            vendor_changes["address"] = a["remit_address"]
        if a.get("services"):
            vendor_changes["services"] = a["services"][:200]
    payee_changed = bool(
        vendor_changes.get("address")
        and (vendor.address or "").strip()
        and vendor_changes["address"].strip() != vendor.address.strip()
    )
    if vendor.active:
        # A vendor in use: a name or an address not known before counts as well.
        # Bills are compared with these (operations.bills).
        from operations.bills import same_address, same_name

        names = [vendor.name, profile.legal_name, profile.dba]
        places = [vendor.address, profile.remit_address]
        payee_changed = payee_changed or any(
            (new or "").strip() and not any(same(new, old) for old in known)
            for new, known, same in (
                (changes.get("legal_name"), names, same_name),
                (changes.get("dba"), names, same_name),
                (changes.get("remit_address"), places, same_address),
                (vendor_changes.get("address"), places, same_address),
            )
        )
    Vendor.objects.filter(pk=vendor.pk).update(**vendor_changes)
    OnboardingRound.objects.filter(pk=rnd.pk).update(
        status=RoundStatus.APPROVED, status_changed_at=now
    )
    record_event(
        "vendor.onboarding_activated",
        request=request,
        target=vendor,
        metadata={"round_id": rnd.pk, "payee_changed": payee_changed},
    )
    transaction.on_commit(_finish_authorized, robust=True)
    _tell_inviter_activated(rnd, vendor)
    if not direct:  # it never had a form, so there is nothing to tell it
        _tell_vendor_activated(rnd, vendor)


def _finish_authorized() -> None:
    """Invoices whose cost a send authorized while the vendor waited (D-SEND-AUTHORIZES)."""
    from operations import authorize

    authorize.finish_waiting()


def _tell_vendor_activated(rnd, vendor) -> None:
    """0.89.0: the vendor hears its form was approved, at the address the
    onboarding link went to (``Vendor.email``). Sent after the approval
    commits; nothing about tax or bank details, and no portal link (vendors
    have no login)."""
    from django.core.mail import send_mail

    from core.text import single_line

    email = (vendor.email or "").strip()
    if not email:
        return
    name = association_name()
    vendor_name = single_line(vendor.name)
    if rnd.mode == RoundMode.UPDATE:
        what = f"{name} approved the updated documents you sent for {vendor_name}."
    else:
        what = (
            f"{name} approved the vendor information form for {vendor_name}. You are now "
            "an active vendor and can be sent work and paid."
        )
    body = (
        f"Hello,\n\n{what}\n\nThank you. You do not need to do anything else for now. "
        f"The association pays vendors by check only, so never send bank details by "
        f"email.\n\nIf you have any questions, reply to this email or contact the "
        f"association's board."
    )
    subject = f"Vendor form approved: {name}"[:200]
    transaction.on_commit(lambda: send_mail(subject, body, None, [email], fail_silently=True))


def _tell_inviter_activated(rnd, vendor) -> None:
    """0.88.0 (owner 2026-12-08, end-to-end hand-offs): whoever sent the
    onboarding link learns the vendor is active and can be used."""
    from accounts.models import User
    from comms.notify import send_now
    from core.scoping import system_access
    from core.text import single_line

    if not rnd.created_by_id:
        return
    with system_access("vendor activated: who sent the link"):
        user = User.objects.filter(pk=rnd.created_by_id, is_active=True).first()
    if user is None or not user.email:
        return
    url = settings.PORTAL_BASE_URL + reverse("vendor_onboarding_review", args=[rnd.pk])
    name = single_line(vendor.name)
    send_now(
        [user.email],
        subject=f"{name} is now an active vendor"[:200],
        body=(
            f"The board approved {name}; it is now an active vendor and can "
            f"be used and paid.\n\n{url}\n"
        ),
        board=True,
        area="Vendors",
    )


def return_to_vendor(
    rnd: OnboardingRound, *, reason: str, vendor_type: str = "", actor, request=None
) -> OnboardingLink:
    """Send it back with a reason: a new link; the submission stays as history.
    A vendor sent on without the form gets the form now; ``vendor_type`` says for
    which work, because the type it was sent with asks for no documents."""
    require(actor, "vendor.onboarding_approve", second=False)  # D170 (EXP-002)
    _refuse_conflicted(actor, rnd, request)
    _require_key()
    reason = (reason or "").strip()
    if not reason:
        raise OnboardingError("Say what the vendor should change.")
    with transaction.atomic():
        rnd = OnboardingRound.objects.select_for_update().get(pk=rnd.pk)
        if rnd.status != RoundStatus.SUBMITTED:
            raise OnboardingError("Only a submitted onboarding can be returned.")
        if not rnd.vendor.email:
            raise OnboardingError("Add the vendor's email address first.")
        submission = latest_submission(rnd)
        if vendor_type and without_form(submission):
            if vendor_type not in VendorType.values:
                raise OnboardingError("Choose the type of work.")
            rnd.answers = {**(rnd.answers or {}), "vendor_type": vendor_type}
        OnboardingDecision.objects.create(
            submission=submission, decision=Decision.RETURN, decided_by=actor, reason=reason[:2000]
        )
        now = timezone.now()
        OnboardingRound.objects.filter(pk=rnd.pk).update(
            status=RoundStatus.RETURNED,
            status_changed_at=now,
            return_reason=reason[:2000],
            answers=rnd.answers,
        )
        profile = profile_of(rnd.vendor)
        if profile is not None and profile.approved_at is None:
            VendorProfile.objects.filter(pk=profile.pk).update(
                status=ProfileStatus.RETURNED, status_changed_at=now
            )
        record_event(
            "vendor.onboarding_decided",
            actor=actor,
            request=request,
            target=rnd.vendor,
            metadata={"submission_id": submission.pk, "decision": Decision.RETURN},
        )
        rnd.status = RoundStatus.RETURNED
        return _new_link(rnd, actor=actor, request=request)


def decline(rnd: OnboardingRound, *, reason: str, actor, request=None) -> None:
    require(actor, "vendor.onboarding_approve", second=False)  # D170 (EXP-002)
    _refuse_conflicted(actor, rnd, request)
    reason = (reason or "").strip()
    if not reason:
        raise OnboardingError("Give a reason for declining.")
    with transaction.atomic():
        rnd = OnboardingRound.objects.select_for_update().get(pk=rnd.pk)
        if rnd.status != RoundStatus.SUBMITTED:
            raise OnboardingError("Only a submitted onboarding can be declined.")
        submission = latest_submission(rnd)
        OnboardingDecision.objects.create(
            submission=submission, decision=Decision.DECLINE, decided_by=actor, reason=reason[:2000]
        )
        now = timezone.now()
        OnboardingRound.objects.filter(pk=rnd.pk).update(
            status=RoundStatus.DECLINED, status_changed_at=now
        )
        profile = profile_of(rnd.vendor)
        if profile is not None and profile.approved_at is None:
            VendorProfile.objects.filter(pk=profile.pk).update(
                status=ProfileStatus.DECLINED, status_changed_at=now
            )
        record_event(
            "vendor.onboarding_decided",
            actor=actor,
            request=request,
            target=rnd.vendor,
            metadata={"submission_id": submission.pk, "decision": Decision.DECLINE},
        )


# --- Conflicts ---------------------------------------------------------------------------


def link_conflict(vendor, person, *, note: str = "", removed: bool = False, actor, request=None):
    """Link (or end the link of) a person to a vendor's conflict disclosure.
    Anyone who invites vendors may add a link. Ending one (EXP-002, D65) is a
    board decision with a reason, taken by a board member who is neither the
    person named nor conflicted on that vendor, never the manager; the rows
    are append-only, so the earlier link stays on record."""
    require(actor, "vendor.onboarding_invite")
    vendor = _vendor(vendor)
    if removed:
        require(actor, "vendor.onboarding_approve", second=False)  # D170 (EXP-002)
        _refuse_conflict_removal(actor, vendor, person, request)
        if not (note or "").strip():
            raise OnboardingError("Say why the conflict link no longer applies.")
    row = VendorConflict.objects.unscoped("link conflict: vendor conflicts").create(
        vendor=vendor, person=person, removed=removed, note=(note or "")[:200], recorded_by=actor
    )
    record_event(
        "vendor.conflict_linked",
        actor=actor,
        request=request,
        target=vendor,
        metadata={"person_id": person.pk, "removed": removed},
    )
    return row


def _refuse_conflict_removal(actor, vendor, person, request) -> None:
    if actor is SYSTEM:
        return
    own = policy.roles_for(actor).person_id == person.pk
    if own or person_conflicted(actor, vendor.pk):
        from core import conflicts

        conflicts.audit_refusal(
            actor, vendor, area="vendor onboarding", action="conflict_remove", request=request
        )
        reason = (
            "You cannot end a conflict link that names you"
            if own
            else "You are named in this vendor's conflict-of-interest disclosure"
        )
        raise OnboardingError(reason + ": another board member decides.")


def possible_conflict_people(text: str):
    """People whose full name appears in a disclosure: a prompt for the
    board, never decided automatically."""
    from community.models import Person
    from core.scoping import system_access

    text = (text or "").lower()
    if len(text) < 5:
        return []
    out = []
    with system_access("vendor conflict names"):
        for person in Person.objects.all().only("pk", "display_name"):
            name = (person.display_name or "").strip().lower()
            if len(name.split()) >= 2 and name in text:
                out.append(person)
    return out


# --- Configuration -----------------------------------------------------------------------


def set_requirement(
    *, vendor_type: str, item: str, required: bool, citation: str, actor, request=None
):
    require(actor, "vendor.onboarding_configure")
    if vendor_type not in VendorType.values or item not in ITEMS:
        raise OnboardingError("Unknown vendor type or item.")
    citation = (citation or "").strip()
    if not citation:
        raise OnboardingError("Give the citation (board resolution or policy) for this change.")
    row = VendorRequirement.objects.create(
        vendor_type=vendor_type,
        item=item,
        required=bool(required),
        citation=citation[:200],
        set_by=actor,
    )
    record_event(
        "vendor.requirement_set",
        actor=actor,
        request=request,
        metadata={"vendor_type": vendor_type, "item": item, "required": bool(required)},
    )
    return row


def save_terms(*, text: str, citation: str = "", actor, request=None) -> VendorTerms:
    require(actor, "vendor.onboarding_configure")
    text = (text or "").strip()
    if not text:
        raise OnboardingError("The terms can't be empty.")
    with transaction.atomic():
        version = (VendorTerms.objects.aggregate(v=Max("version"))["v"] or 0) + 1
        terms = VendorTerms.objects.create(
            version=version, text=text[:20000], citation=(citation or "")[:200], created_by=actor
        )
    record_event("vendor.terms_saved", actor=actor, request=request, metadata={"version": version})
    return terms


# --- Documents: viewing, history, retention ---------------------------------------------


def may_view_file(user, vf: VendorFile) -> bool:
    if vf.kind == "w9":
        return policy.can(user, "vendor.w9_view")
    return policy.can(user, "vendor.onboarding_review")


def open_file(vf: VendorFile, *, actor, request=None) -> bytes:
    """Decrypt a vendor document for an authorised download. Audited (ids
    only); refused unless the latest scan allows downloads."""
    from documents.services import scan_allows_download

    if vf.kind == "w9":
        require(actor, "vendor.w9_view")
    else:
        require(actor, "vendor.onboarding_review")
    if not vendor_crypto.configured():
        raise OnboardingError(vendor_crypto.MISSING_TEXT)
    if vf.pk in _disposed_file_ids():
        raise OnboardingError("This document was disposed of after its retention period.")
    scan = latest_scan(vf)
    if not scan_allows_download(scan):
        raise OnboardingError("This file can't be opened until the malware scan passes.")
    stored = vf.file.name
    if not vf.file.storage.exists(stored) and vf.file.storage.exists(_aside(stored)):
        stored = _aside(stored)  # a key change stopped halfway; its next run puts it back
    with vf.file.storage.open(stored, "rb") as fh:
        try:
            data = vendor_crypto.decrypt(fh.read(), vf.storage_name)
        except vendor_crypto.VendorKeyMismatch as exc:
            raise OnboardingError(str(exc)) from exc
    action = "vendor.w9_viewed" if vf.kind == "w9" else "vendor.document_viewed"
    meta = {"file_id": vf.pk, "scan": scan}
    if vf.kind != "w9":
        meta["kind"] = vf.kind
    record_event(action, actor=actor, request=request, target=vf.round.vendor, metadata=meta)
    return data


def access_history(vendor, limit: int = 100):
    """Who opened this vendor's documents (audit rows: ids and dates only)."""
    from audit.models import AuditEvent

    vendor = _vendor(vendor)
    return (
        AuditEvent.objects.filter(
            action__in=["vendor.w9_viewed", "vendor.document_viewed"],
            target_type="operations.vendor",
            target_id=str(vendor.pk),
        )
        .select_related("actor")
        .order_by("-occurred_at")[:limit]
    )


def _today() -> datetime.date:
    return timezone.localdate()


def retention_years() -> int:
    from community.rules import rule

    return max(1, int(rule("vendor.w9_retention_years") or 4))


def _w9_approved_on() -> dict[int, datetime.datetime]:
    """{file id: when the board's last approval made it the vendor's W-9}."""
    out: dict[int, datetime.datetime] = {}
    decisions = OnboardingDecision.objects.filter(
        decision=Decision.APPROVE, submission__round__status=RoundStatus.APPROVED
    ).select_related("submission")
    latest: dict[int, OnboardingSubmission] = {}
    for sub in OnboardingSubmission.objects.filter(round__status=RoundStatus.APPROVED):
        held = latest.get(sub.round_id)
        if held is None or sub.number > held.number:
            latest[sub.round_id] = sub
    for d in decisions:  # oldest first
        if latest[d.submission.round_id].pk != d.submission_id:
            continue  # approved once, then returned: not the submission in force
        for f in d.submission.files:
            if f["kind"] == "w9":
                out[f["id"]] = d.created_at
    return out


def retention_due(on: datetime.date | None = None) -> list[dict]:
    """W-9s past their retention: kept ``vendor.w9_retention_years`` after
    the last calendar year in which the vendor was paid while it was the
    vendor's W-9 (the last 1099 year it supports), or after the year it was
    received if never paid. A W-9 is the vendor's from the board's approval
    until the next one is approved: an upload still waiting replaces
    nothing. Listed for two-person disposal."""
    from operations.models import InvoicePayment

    on = on or _today()
    years = retention_years()
    disposed = _disposed_file_ids()
    out = []
    w9s = list(
        VendorFile.objects.filter(kind="w9").select_related("round__vendor").order_by("uploaded_at")
    )
    by_vendor: dict[int, list[VendorFile]] = {}
    for f in w9s:
        by_vendor.setdefault(f.round.vendor_id, []).append(f)
    approved = _w9_approved_on()
    for vendor_id, files in by_vendor.items():
        current = VendorProfile.objects.filter(vendor_id=vendor_id).values_list(
            "w9_file_id", flat=True
        )
        current_id = next(iter(current), None)
        for f in files:
            if f.pk in disposed:
                continue
            start = timezone.localdate(f.uploaded_at)
            last_paid = None
            if f.pk == current_id or f.pk in approved:  # else never the vendor's W-9
                payments = InvoicePayment.made.filter(
                    invoice__vendor_id=vendor_id,
                    paid_on__gte=start,
                    amount_cents__gt=0,
                    taken_back__isnull=True,
                )
                later = [
                    approved[g.pk]
                    for g in files
                    if g.pk in approved and approved[g.pk] > approved.get(f.pk, approved[g.pk])
                ]
                if later and f.pk != current_id:
                    # Through the day it was replaced: that day's payments may be either's.
                    payments = payments.filter(paid_on__lte=timezone.localdate(min(later)))
                last_paid = payments.aggregate(d=Max("paid_on"))["d"]
            if f.pk == current_id and Vendor.objects.filter(pk=vendor_id, active=True).exists():
                continue  # the W-9 an active vendor is paid under now
            support_year = max(last_paid.year if last_paid else start.year, start.year)
            keep_until = datetime.date(support_year + years, 12, 31)
            if on > keep_until:
                proposal = f.disposals.filter(step=DisposalStep.PROPOSE).first()
                out.append(
                    {
                        "file": f,
                        "vendor": f.round.vendor,
                        "support_year": support_year,
                        "keep_until": keep_until,
                        "proposal": proposal,
                    }
                )
    return out


def _require_fresh_dispose(request) -> None:
    """Disposing of a vendor document (proposing and confirming) needs a
    fresh passkey or authenticator check (D168), as its approval rule says."""
    from core import approval_rules, fresh_mfa

    if approval_rules.fresh_on(W9_RULE):
        fresh_mfa.require(
            request, error=OnboardingError, seconds=approval_rules.fresh_seconds(W9_RULE)
        )


def propose_disposal(vf: VendorFile, *, reason: str, actor, request=None) -> VendorFileDisposal:
    """Propose disposing of a vendor document past retention. At High a
    second board member confirms; at Medium and Low it takes effect after a
    7-day notice to the board, any of whom may cancel it (D111)."""
    from core import approval_rules

    require(actor, "vendor.w9_dispose")
    _require_fresh_dispose(request)
    if vf.pk not in {r["file"].pk for r in retention_due()}:
        raise OnboardingError("This document isn't past its retention period.")
    try:
        with transaction.atomic():
            row = VendorFileDisposal.objects.create(
                file=vf,
                step=DisposalStep.PROPOSE,
                by=actor,
                reason=(reason or "Retention ended")[:200],
            )
            record_event(
                "vendor.document_disposal",
                actor=actor,
                request=request,
                target=vf.round.vendor,
                metadata={"file_id": vf.pk, "step": "propose"},
            )
            if approval_rules.starter_may_approve(W9_RULE):
                approval_rules.propose(
                    W9_RULE,
                    W9_DELAYED_KIND,
                    actor=actor,
                    request=request,
                    target=vf,
                    summary="Dispose of a vendor document past its retention period",
                    approvals_needed=0,
                )
    except IntegrityError as exc:
        raise OnboardingError("Disposal is already proposed.") from exc
    return row


W9_DELAYED_KIND = "vendor.w9_disposal"


def _confirm_row(vf, by, reason):
    row = VendorFileDisposal.objects.create(
        file=vf, step=DisposalStep.CONFIRM, by=by, reason=reason
    )
    transaction.on_commit(lambda: _remove_bytes(vf))
    return row


def _remove_bytes(vf: VendorFile) -> bool:
    """Take a disposed document out of the store. The disposal is recorded
    first; when the store fails, ``finish_disposals`` tries again daily."""
    storage, name = vf.file.storage, vf.file.name
    try:
        for stored in (name, _aside(name)):
            if storage.exists(stored):
                storage.delete(stored)
    except Exception as exc:  # any store error: the bytes may still be there
        logger.warning(
            "vendor.disposal_not_removed",
            extra={"file_id": vf.pk, "exc_type": type(exc).__name__},
        )
        return False
    return True


def finish_disposals() -> int:
    """Daily: remove the stored bytes of any disposed document the store
    failed to delete. Returns how many are still there."""
    left = 0
    for vf in VendorFile.objects.filter(disposals__step=DisposalStep.CONFIRM).order_by("pk"):
        left += not _remove_bytes(vf)
    if left:  # the job fails, so System administration shows it
        raise OnboardingError(f"{left} disposed vendor document(s) could not be removed.")
    return left


def _apply_w9_delayed(action) -> str:
    vf = VendorFile.objects.filter(pk=int(action.target_id)).first()
    if vf is None:
        return "The document no longer exists."
    if vf.disposals.filter(step=DisposalStep.CONFIRM).exists():
        return "The document had already been disposed of."
    if vf.pk not in {r["file"].pk for r in retention_due()}:
        return "The document is no longer past its retention period."
    proposal = vf.disposals.filter(step=DisposalStep.PROPOSE).first()
    _confirm_row(vf, action.proposed_by, proposal.reason if proposal else "Retention ended")
    record_event(
        "vendor.document_disposal",
        actor=None,
        target=vf.round.vendor,
        metadata={"file_id": vf.pk, "step": "confirm"},
    )
    return ""


def _url_w9_delayed(action) -> str:
    from django.urls import reverse

    return reverse("vendor_w9_retention")


def register_delayed() -> None:
    from core import delayed

    delayed.register(
        W9_DELAYED_KIND,
        delayed.Handler(
            apply=_apply_w9_delayed, url=_url_w9_delayed, area="Vendors", rule_key=W9_RULE
        ),
    )


def confirm_disposal(vf: VendorFile, *, actor, request=None) -> VendorFileDisposal:
    """A second board member confirms (at any level, sooner than a notice
    period); in initial setup mode the proposer alone with a fresh second
    factor (D112)."""
    from core import approval_rules, delayed

    require(actor, "vendor.w9_dispose")
    _require_fresh_dispose(request)
    proposal = vf.disposals.filter(step=DisposalStep.PROPOSE).first()
    if proposal is None:
        raise OnboardingError("Another board member must propose the disposal first.")
    alone = ""
    if proposal.by_id == actor.pk:
        alone = approval_rules.fallback(W9_RULE, actor, request, started_at=proposal.created_at)
        if not alone:
            pending = delayed.open_for(vf, W9_DELAYED_KIND)
            if pending is not None:
                raise OnboardingError(
                    "Your proposal takes effect on "
                    f"{delayed.when(delayed.state(pending).effective_at)} unless a board member "
                    "cancels it; another board member may confirm it sooner."
                )
            raise OnboardingError(
                approval_rules.refusal(W9_RULE, "A different board member confirms the disposal.")
            )
    if vf.pk not in {r["file"].pk for r in retention_due()}:
        raise OnboardingError("This document isn't past its retention period.")
    try:
        with transaction.atomic():
            row = VendorFileDisposal.objects.create(
                file=vf, step=DisposalStep.CONFIRM, by=actor, reason=proposal.reason
            )
            pending = delayed.open_for(vf, W9_DELAYED_KIND)
            if pending is not None:
                delayed.cancel(
                    pending, actor=actor, request=request, note="Confirmed.", _system=True
                )
            if alone:
                approval_rules.record_alone(
                    W9_RULE, actor, request, "vendor.w9_dispose", vf, basis=alone
                )
    except IntegrityError as exc:
        raise OnboardingError("Already disposed of.") from exc
    _remove_bytes(vf)
    record_event(
        "vendor.document_disposal",
        actor=actor,
        request=request,
        target=vf.round.vendor,
        metadata={"file_id": vf.pk, "step": "confirm"},
    )
    return row


def stored_document_count() -> int:
    """Vendor documents still held (not disposed of): what the vendor
    document key protects. Keys and connections refuses to remove the key
    while any exist (review BUG-003 / EXP-003, 0.44.0)."""
    disposed = _disposed_file_ids()
    return sum(
        1
        for pk, name in VendorFile.objects.values_list("pk", "file")
        if name and pk not in disposed
    )


def _aside(name: str) -> str:
    """Where ``reencrypt_all`` keeps the old bytes while it writes the new."""
    return f"{name}.before-reencrypt"


def _finish_interrupted(vf: VendorFile) -> None:
    """A run stopped between setting the old bytes aside and removing them:
    keep the document if it opens, else put the old bytes back."""
    from django.core.files.base import ContentFile

    storage, name = vf.file.storage, vf.file.name
    if not storage.exists(_aside(name)):
        return
    if storage.exists(name):
        with storage.open(name, "rb") as fh:
            try:
                vendor_crypto.decrypt(fh.read(), vf.storage_name)
            except vendor_crypto.VendorKeyMismatch:
                pass
            else:
                storage.delete(_aside(name))
                return
    with storage.open(_aside(name), "rb") as fh:
        old = fh.read()
    vendor_crypto.decrypt(old, vf.storage_name)  # no key opens it: nothing is touched
    if storage.exists(name):
        storage.delete(name)
    if storage.save(name, ContentFile(old)) != name:
        raise vendor_crypto.VendorKeyMismatch()
    storage.delete(_aside(name))
    logger.warning("vendor.reencrypt_put_back", extra={"file_id": vf.pk})


def reencrypt_all() -> int:
    """Rewrite every stored blob under the current key (after rotation).

    Never loses a document (review BUG-007, 0.44.0): the old blob is first
    copied aside, the new one written and read back, and only then is the
    copy removed; a worker killed in between leaves the copy (named
    ``<name>.before-reencrypt``) in the store, which the next run puts back
    and ``open_file`` reads meanwhile. A document no configured key
    opens is skipped and counted, not a stop for the whole run."""
    from django.core.files.base import ContentFile

    if not vendor_crypto.configured():
        raise vendor_crypto.VendorKeyMissing()
    disposed = _disposed_file_ids()
    count = skipped = 0
    for vf in VendorFile.objects.order_by("id"):
        if vf.pk in disposed or not vf.file.name:
            continue
        try:
            _finish_interrupted(vf)
        except vendor_crypto.VendorKeyMismatch:
            skipped += 1
            logger.warning("vendor.reencrypt_unreadable", extra={"file_id": vf.pk})
            continue
        with vf.file.open("rb") as fh:
            blob = fh.read()
        try:
            if vendor_crypto.key_index(blob, vf.storage_name) == 0:
                continue
            plaintext = vendor_crypto.decrypt(blob, vf.storage_name)
        except vendor_crypto.VendorKeyMismatch:
            skipped += 1
            logger.warning("vendor.reencrypt_unreadable", extra={"file_id": vf.pk})
            continue
        fresh = vendor_crypto.encrypt(plaintext, vf.storage_name)
        storage, name = vf.file.storage, vf.file.name
        aside = storage.save(_aside(name), ContentFile(blob))
        storage.delete(name)
        saved = storage.save(name, ContentFile(fresh))
        if saved != name:  # the store chose another name: keep the copy, say so
            logger.error("vendor.reencrypt_renamed", extra={"file_id": vf.pk})
            storage.delete(saved)
            storage.save(name, ContentFile(blob))
            continue
        with storage.open(name, "rb") as fh:
            if vendor_crypto.decrypt(fh.read(), vf.storage_name) != plaintext:
                raise vendor_crypto.VendorKeyMismatch()
        storage.delete(aside)
        count += 1
    record_event("vendor.files_reencrypted", metadata={"count": count, "skipped": skipped})
    return count


# --- Vendor file summary (PDF, no TIN) --------------------------------------------------


def vendor_file_pdf(vendor, *, actor, request=None) -> bytes:
    from core import pdf
    from core.dates import short_date

    require(actor, "vendor.onboarding_review")
    vendor = _vendor(vendor)
    profile = profile_of(vendor)
    a = (profile.approved_answers if profile else {}) or {}
    approved = (
        short_date(timezone.localdate(profile.approved_at))
        if profile is not None and profile.approved_at
        else "-"
    )
    lines = [
        *pdf.letterhead(),
        ("heading", f"Vendor file: {vendor.name}"),
        (
            "small",
            f"{association_name()}. Prepared {short_date(timezone.localdate())}. "
            "No tax identification number is held outside the encrypted W-9.",
        ),
        ("gap", ""),
        ("normal", f"Status: **{_status_text(vendor)}**"),
    ]
    if profile is not None:
        lines += [
            ("normal", f"Work type: {profile.get_vendor_type_display()}"),
            ("normal", f"Legal name: {profile.legal_name or '-'}"),
            ("normal", f"Doing business as: {profile.dba or '-'}"),
            ("normal", f"Taxed as: {profile.get_entity_type_display() or '-'}"),
            ("normal", f"Form 1099: {_yes_no(eligible_for_1099(vendor))} ({CITATION_1099})"),
            ("normal", f"Remit-to address (checks only): {remit_address(vendor, profile) or '-'}"),
            (
                "normal",
                f"W-9 on file: {_yes_no(w9_on_file(vendor))}"
                + (
                    f", received {short_date(profile.w9_received_on)} ({profile.w9_revision})"
                    if profile.w9_received_on
                    else ""
                ),
            ),
            (
                "normal",
                f"General liability: {a.get('coi_gl_carrier') or '-'}, "
                f"{_money(a.get('coi_gl_amount_cents'))}, "
                f"expires {a.get('coi_gl_expires') or '-'}",
            ),
            (
                "normal",
                f"Auto liability: {a.get('coi_auto_carrier') or '-'}, "
                f"expires {a.get('coi_auto_expires') or '-'}",
            ),
            (
                "normal",
                "Workers' compensation: "
                + {
                    "certificate": f"certificate, {a.get('workers_comp_carrier') or '-'}, "
                    f"expires {a.get('workers_comp_expires') or '-'}",
                    "exempt": "exemption statement on file",
                }.get(a.get("workers_comp_mode"), "-"),
            ),
            (
                "normal",
                f"PA Home Improvement Contractor registration: {profile.hic_registration or '-'}",
            ),
            ("normal", f"Licenses: {profile.licences or '-'}"),
            (
                "normal",
                "Conflict of interest disclosed: "
                + (
                    "Yes"
                    if profile.conflict_disclosed
                    else "Not asked"
                    if a.get("without_form") and not a.get("conflict")
                    else "No"
                ),
            ),
            (
                "normal",
                f"Approved: {approved}",
            ),
        ]
    else:
        lines.append(
            (
                "normal",
                "Added before vendor onboarding; missing: "
                + (", ".join(missing_for_grandfathered(vendor)) or "nothing"),
            )
        )
    lines.append(("gap", ""))
    lines.append(("note", PREPARER_CAVEAT))
    record_event("vendor.file_summary_downloaded", actor=actor, request=request, target=vendor)
    return pdf.render(lines, title=f"Vendor file {vendor.pk}")


def _money(cents) -> str:
    from core.money import format_cents

    return format_cents(int(cents)) if cents else "-"


def _yes_no(value) -> str:
    return {True: "Yes", False: "No"}.get(value, "Not known yet")


def _status_text(vendor) -> str:
    profile = profile_of(vendor)
    if profile is None:
        return "Active (added before vendor onboarding)" if vendor.active else "Inactive"
    if profile.approved_at and vendor.active:
        return "Active (approved by the board)"
    if dropped(vendor):
        return "Not being added"
    if not_sent_yet(vendor):
        return "Not approved yet: send the form, or continue without it if no documents are needed"
    return profile.get_status_display()


def status_text(vendor) -> str:
    return _status_text(_vendor(vendor))


# --- Vendor tax forms (0.55): W-9s the association receives, missing W-9s -----------


def record_w9(vendor, *, uploaded, answers: dict, actor, request=None) -> OnboardingRound:
    """A W-9 the association received by mail or email, uploaded on the
    vendor's onboarding page: the same checks, scan and encryption as the
    vendor's own upload, as a W-9 update round that the board approves like
    any other (never the person who recorded it, D79)."""
    require(actor, "vendor.onboarding_invite")
    _require_key()
    vendor = _vendor(vendor)
    data = {k: answers.get(k, "") for k in W9_FIELDS}
    data["w9_revision_confirmed"] = bool(answers.get("w9_revision_confirmed"))
    with transaction.atomic():
        Vendor.objects.select_for_update().filter(pk=vendor.pk).exists()
        if OnboardingRound.objects.filter(vendor=vendor, status__in=OPEN_ROUND_STATES).exists():
            raise OnboardingError(
                "This vendor already has an onboarding request open; record the W-9 there "
                "or cancel it first."
            )
        _ensure_profile(vendor, actor)
        rnd = OnboardingRound.objects.create(
            vendor=vendor, mode=RoundMode.UPDATE, items=["w9"], created_by=actor
        )
        rnd = save_answers(rnd, data)
        vf = upload_file(rnd, "w9", uploaded, request=request)
        rnd.refresh_from_db()
        submit(rnd, request=request)
        record_event(
            "vendor.w9_recorded",
            actor=_user(actor),
            request=request,
            target=vendor,
            metadata={"round_id": rnd.pk, "file_id": vf.pk},
        )
    rnd.refresh_from_db()
    return rnd


def request_w9(vendor, *, actor, request=None) -> OnboardingRound:
    """One click: email the vendor a link to the onboarding form asking for
    its W-9 only (an update round)."""
    return request_update(vendor, items=["w9"], actor=actor, request=request)


def w9_requested(vendor) -> OnboardingRound | None:
    """An open round that asks this vendor for its W-9, if any."""
    for rnd in OnboardingRound.objects.filter(
        vendor_id=vendor if isinstance(vendor, int) else vendor.pk,
        status__in=OPEN_ROUND_STATES,
    ):
        if "w9" in round_items(rnd):
            return rnd
    return None


def _reimbursement_payee(vendor) -> bool:
    from operations.reimbursements import PAYEE_NAME

    return vendor.name == PAYEE_NAME and vendor.services == "reimbursements"


def needs_w9(vendor) -> bool:
    """A W-9 is wanted and none is held: a vendor that may get a 1099
    (eligible, or not yet known) other than the reimbursements payee (D77)."""
    vendor = _vendor(vendor)
    if _reimbursement_payee(vendor) or w9_on_file(vendor):
        return False
    eligible = eligible_for_1099(vendor)
    if eligible is None:
        # Not chased when its kind of work asks for no W-9 (the board's table). How
        # it is taxed stays "not known", so the January 1099 list still shows it.
        if profile_of(vendor) is None and not mail_service(vendor):
            return True
        return "w9" in required_documents(vendor)
    return eligible


W9_WARNING_STATES = ("pending_approval", "approved", "paid")


def invoice_w9_warning(invoice) -> str:
    """The warning an invoice shows while it is up for approval, approved or
    paid and its vendor has no W-9 (blank otherwise)."""
    if invoice.state not in W9_WARNING_STATES or not needs_w9(invoice.vendor_id):
        return ""
    name = invoice.vendor.name
    asked = w9_requested(invoice.vendor_id)
    text = (
        f"{name} has no W-9 on file. The association needs one to prepare the year-end "
        "Form 1099 (IRS Form W-9 instructions)."
    )
    if asked is not None:
        text += f" A W-9 was requested on {timezone.localdate(asked.created_at):%b %-d, %Y}."
    return text


def vendors_missing_w9(today: datetime.date | None = None) -> list[Vendor]:
    """Vendors with an approved invoice, or paid this year or last, that
    need a W-9 and have none."""
    from django.db.models import Q

    from operations.models import Invoice, InvoicePayment

    today = today or timezone.localdate()
    # One query (0.56.0): both vendor lists as subqueries.
    approved = Invoice.objects.filter(state="approved").values("vendor_id")
    paid = InvoicePayment.made.filter(
        paid_on__year__gte=today.year - 1, amount_cents__gt=0, taken_back__isnull=True
    ).values("invoice__vendor_id")
    vendors = Vendor.objects.filter(Q(pk__in=approved) | Q(pk__in=paid)).order_by("name")
    return [v for v in vendors if needs_w9(v)]


def w9_my_items(user, today: datetime.date | None = None) -> list:
    """ "Request W-9 from <vendor>" for the board and the manager: the
    vendor's onboarding page, where one button emails the W-9 link (with
    vendor onboarding off: the vendor record, to tick W-9 on file)."""
    from core.my_items import Item

    if not policy.can(user, "vendor.onboarding_invite"):
        return []
    onboarding = _feature_on()
    out = []
    # At the board without the form: nothing to ask the vendor meanwhile.
    vendors = vendors_missing_w9(today)
    sent = _waiting().filter(status=RoundStatus.SUBMITTED, vendor__in=vendors)
    waiting = set(sent.values_list("vendor", flat=True)) if vendors and onboarding else set()
    for vendor in vendors:
        if vendor.pk in waiting:
            continue
        if onboarding and w9_requested(vendor) is not None:
            continue
        if onboarding:
            url = reverse("vendor_onboarding_vendor", args=[vendor.pk]) + "#request-w9"
            detail = "Approved or paid invoices, no W-9 on file: email the vendor the W-9 form"
        else:
            url = reverse("vendor_detail", args=[vendor.pk])
            detail = (
                "Approved or paid invoices, no W-9 on file: ask for one, then check W-9 on file"
            )
        out.append(
            Item(
                "Vendors",
                f"Request W-9 from {vendor.name}",
                detail,
                url,
                "warning",
                action_label="Request W-9",
                action_url=url,
            )
        )
    return out


# --- My items ----------------------------------------------------------------------------


def _waiting():
    """Full requests still open, with the vendor or with the board."""
    return OnboardingRound.objects.filter(status__in=OPEN_ROUND_STATES, mode=RoundMode.FULL)


def my_items(user) -> list:
    from django.db.models import Q

    from core import approval_rules
    from core.dates import short_date
    from core.my_items import Item

    out = []
    if not _feature_on():
        return out
    if policy.can(user, "vendor.onboarding_approve"):
        for rnd in OnboardingRound.objects.filter(status=RoundStatus.SUBMITTED).select_related(
            "vendor"
        ):
            if approval_refusal(rnd, user, shown=True):
                continue
            submission = latest_submission(rnd)
            have = len(approvers(submission)) if submission else 0
            own = approval_rules.needs_second(RULE) and started_by(rnd, user)
            part = (
                "You sent this one" if rnd.created_by_id == user.pk else _own_part(rnd, user, "one")
            )
            flags = approval_flags(rnd, submission)
            out.append(
                Item(
                    "Vendors",
                    f"Review vendor onboarding: {rnd.vendor.name}",
                    (f"{part}: you would approve it alone · " if own else "")
                    + f"{have} of {approvals_needed()} approvals · submitted "
                    f"{short_date(timezone.localdate(rnd.status_changed_at))}"
                    + (f" · Read before you approve: {'; '.join(flags)}" if flags else ""),
                    reverse("vendor_onboarding_review", args=[rnd.pk]),
                    "warning",
                    decision=("vendor_activation", rnd.pk),
                    seen=approved_version(rnd, shown=True),
                )
            )
    if policy.can(user, "vendor.onboarding_invite"):
        from operations import vendor_chase

        chasing = vendor_chase.on() is not None
        if chasing:
            out.extend(vendor_chase.my_items(user))
        now = timezone.now()
        for rnd in OnboardingRound.objects.filter(status__in=VENDOR_EDITABLE_STATES).select_related(
            "vendor"
        ):
            if rnd.links.filter(ended_at__isnull=True, expires_at__gt=now).exists():
                continue
            if rnd.created_by_id is None and rnd.status == RoundStatus.DRAFT and chasing:
                continue  # the portal sends the next one, or says nobody answered
            out.append(
                Item(
                    "Vendors",
                    f"{rnd.vendor.name}: onboarding link expired",
                    "Send a new link or cancel the request",
                    reverse("vendor_onboarding_review", args=[rnd.pk]),
                    "warning",
                )
            )
        for profile in (
            VendorProfile.objects.filter(approved_at__isnull=True, status=ProfileStatus.INVITED)
            .exclude(vendor__onboarding_rounds__status__in=OPEN_ROUND_STATES)  # as not_sent_yet
            # A form called off before the vendor sent it back leaves nothing to finish.
            .filter(
                Q(vendor__onboarding_rounds__isnull=True)
                | Q(vendor__onboarding_rounds__submissions__isnull=False)
            )
            .distinct()
            .select_related("vendor")
            .order_by("vendor__name")
        ):
            out.append(
                Item(
                    "Vendors",
                    f"Finish adding {profile.vendor.name}",
                    "Not waiting for the board yet, so it can't be paid",
                    reverse("vendor_detail", args=[profile.vendor_id]) + "#vendor-onboarding",
                    "info",
                )
            )
    if policy.can(user, "vendor.manage"):
        profiled = VendorProfile.objects.values_list("vendor_id", flat=True)
        rows = Vendor.objects.filter(active=True).exclude(pk__in=profiled)
        for vendor in rows.exclude(pk__in=_waiting().values("vendor")):
            gaps = missing_for_grandfathered(vendor)
            if gaps:
                out.append(
                    Item(
                        "Vendors",
                        f"Complete onboarding for {vendor.name}",
                        "Missing: " + ", ".join(gaps),
                        reverse("vendor_onboarding_vendor", args=[vendor.pk]),
                        "info",
                    )
                )
    if policy.can(user, "vendor.w9_dispose"):
        due = retention_due()
        if due:
            out.append(
                Item(
                    "Vendors",
                    f"{len(due)} W-9{'s' if len(due) != 1 else ''} past retention to review for "
                    "disposal",
                    "The board disposes of each",
                    reverse("vendor_w9_retention"),
                    "info",
                )
            )
    return out
