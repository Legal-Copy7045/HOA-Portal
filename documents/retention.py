"""Records retention by document category (D72).

Each library category has a rule ``records.keep_years.<category>`` (years;
0 keeps forever) counted from a fixed point (``community.rules
.RECORDS_SCHEDULE``):

* ``date``: the document's date (``Document.dated_on``, else the day it was
  added); every version of the document is then due;
* ``superseded``: the day a newer version replaced it; only replaced
  versions are ever due, the current one never;
* ``contract_end``: the end of the contract whose renewal terms hold the
  document (documents/renewals.py), once that contract has ended and was not
  renewed by itself; a contract document no contract points at counts from
  its date.

Nothing is removed silently. The nightly task only lists what is due
(append-only ``RetentionScan``, counts only) and tells the board when the
list grows; the board's Records retention page shows it. A board member
proposes disposal of some or all of it with a reason (``DisposalRequest``);
a *different* board member confirms (``DisposalDecision``), and only then is
each stored file removed, with a permanent ``DocumentDisposal`` record (what,
the rule, when, who proposed, who confirmed, why). The version's row (name,
size, checksum, uploader) is never changed or deleted. A legal hold on the
document or its category stops disposal at every step. A document whose
every version has been disposed of is archived (owners no longer see it).

Backups taken before a disposal still hold the file until they age out
under the backup schedule; the page says so.

Security level (D111): at High a second board member confirms. At Medium
and Low the proposal alone takes effect after a 7-day notice to every board
member, any of whom may cancel it (``core/delayed.py``, kind
``records.disposal``); a second board member may still confirm it sooner.
In initial setup mode (D112) the proposer confirms alone with a fresh
second factor, and a notice period ends at once.
"""

from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass

from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from audit.services import record_event
from community.rules import (
    AFTER_CONTRACT_END,
    AFTER_DATE,
    BASIS_PHRASES,
    RECORDS_SCHEDULE,
    rule,
)
from core import policy
from core.file_store import delete_kept_copy, uploading
from core.locks import lock
from core.policy import require
from core.scoping import system_access
from documents.models import (
    Category,
    ContractTerms,
    DisposalCertificate,
    DisposalDecision,
    DisposalRequest,
    DisposalRequestItem,
    Document,
    DocumentDisposal,
    DocumentVersion,
    LegalHold,
    LegalHoldRelease,
    RenewalType,
    RetentionScan,
    SignedCopy,
    SigningDraft,
)

log = logging.getLogger(__name__)

PERMISSION = "records_retention.manage"
BASIS = {category: basis for category, _label, basis, _d in RECORDS_SCHEDULE}
LABELS = {category: label for category, label, _b, _d in RECORDS_SCHEDULE}


class RetentionError(ValueError):
    pass


# D109: categories the law keeps for good. Their files are never due, whatever
# the board's setting says (the page says so): minutes of members' and board
# meetings are corporate records (15 Pa.C.S. § 5508); the Declaration, Bylaws
# and their amendments are the community's founding records (68 Pa.C.S.
# § 5205, § 5219).
PERMANENT = {
    "minutes": "15 Pa.C.S. § 5508 (corporate minutes)",
    "governing": "68 Pa.C.S. § 5205, § 5219 (the Declaration, Bylaws and amendments)",
}

# D109: every other kind of stored record, and what retention applies to it.
# Append-only by rule (CLAUDE.md "Append-only"): never disposed of, here or
# anywhere. Listed on Records retention so the schedule is complete.
OTHER_KINDS = [
    (
        "Files attached to architectural requests, notices, owner requests, invoices, "
        "reimbursements and claims",
        "Kept with their record for good: they are part of an append-only decision, invoice "
        "or notice and are never disposed of.",
    ),
    (
        "Ledger entries, payments, deposits, reconciliations, the books and year-end packages",
        "Financial records: append-only, kept for good (68 Pa.C.S. § 5316).",
    ),
    (
        "Votes, ballots, secret-ballot choices, elections, surveys and resolutions",
        "Vote and decision records: append-only, kept for good; how a home voted on a secret "
        "ballot is never shown.",
    ),
    (
        "Audit events, Sysadmin activity, incidents and disposal records",
        "Audit records: append-only, kept for good. Network addresses alone are removed after "
        "AUDIT_IP_RETENTION_DAYS (the removal is itself audited).",
    ),
    (
        "Vendors' W-9 forms",
        "Disposed of on Vendor W-9 retention, as the board's Approval rules say (D79).",
    ),
    (
        "Uploaded homes-and-owners register files",
        "Removed by the board or after REGISTER_IMPORT_FILE_DAYS (D54).",
    ),
    (
        "Contact details of people who have left",
        "Cleared after the Contact retention rule (Privacy and retention step).",
    ),
    (
        "Subjects and recipients on Sends and deliveries",
        "Removed after two years. That an email was sent, and whether it was delivered, is kept "
        "for good without its subject.",
    ),
    (
        "Server error counts, provider test results, job history",
        "Operations data with no personal information, removed after their own periods "
        "(server errors after RETENTION_DAYS, provider tests after 90 days, finished jobs "
        "after 14 days).",
    ),
]

KEPT_FOREVER = (
    "Everything is kept by the board's choice, so nothing can be disposed of. Switch to "
    "following the retention schedule in the settings to dispose of files."
)


def rule_key(category: str) -> str:
    return f"records.keep_years.{category}"


def keep_forever() -> bool:
    """The board's choice to keep every record forever (D127): no scan, no
    proposal and no disposal while it is on. The years stay editable."""
    return bool(rule("records.keep_forever"))


def keep_years(category: str) -> int:
    if category not in BASIS or category in PERMANENT:
        return 0
    return int(rule(rule_key(category)) or 0)


def plus_years(day: datetime.date, years: int) -> datetime.date:
    try:
        return day.replace(year=day.year + years)
    except ValueError:  # 29 February
        return day.replace(year=day.year + years, day=28)


def schedule() -> list[dict]:
    """The schedule as the board's page shows it."""
    return [
        {
            "category": category,
            "label": Category(category).label,
            "what": label,
            "basis": BASIS_PHRASES[basis],
            "years": keep_years(category),
            "key": rule_key(category),
            "permanent": PERMANENT.get(category, ""),
            "forever": keep_forever() or keep_years(category) == 0,
        }
        for category, label, basis, _d in RECORDS_SCHEDULE
    ]


@dataclass
class DueVersion:
    version: DocumentVersion
    document: Document
    basis: str
    years: int
    kept_until: datetime.date
    held: bool = False
    pending: DisposalRequest | None = None

    @property
    def basis_phrase(self) -> str:
        return BASIS_PHRASES[self.basis]


def active_holds():
    return LegalHold.objects.filter(release__isnull=True)


def holds_shown(user) -> list[LegalHold]:
    """The active holds for the Records retention page. Whoever runs retention sees
    every hold; one on a document they may not open says so (``hidden``) in place of
    its title, its reason and who placed it."""
    holds = list(active_holds().select_related("document", "placed_by"))
    wanted = {h.document_id for h in holds if h.document_id}
    seen = set(Document.objects.for_user(user).filter(pk__in=wanted).values_list("pk", flat=True))
    for h in holds:
        h.hidden = bool(h.document_id) and h.document_id not in seen
    return holds


def openable(user, documents) -> set[int]:
    """Which of these documents this board member may open: the page names no other."""
    ids = {d.pk for d in documents}
    return set(Document.objects.for_user(user).filter(pk__in=ids).values_list("pk", flat=True))


def _held(document: Document, holds: list[LegalHold]) -> bool:
    return any(h.document_id == document.pk or h.category == document.category for h in holds)


def _contract_ends(today) -> dict[int, datetime.date]:
    """document id -> the day its contract ended (contracts that are over and
    did not renew by themselves). Documents of contracts still running are
    absent (and so never due)."""
    from documents.models import RenewalChoice, RenewalDecision
    from documents.renewals import contract_term

    out: dict[int, datetime.date | None] = {}
    rows = list(ContractTerms.objects.filter(document__isnull=False).select_related("contract"))
    # Every contract's decisions in one query (keyed by contract and term end).
    decisions = {
        (d.contract_id, d.term_ends_on): d
        for d in RenewalDecision.objects.filter(contract_id__in=[t.contract_id for t in rows])
    }
    for terms in rows:
        contract = terms.contract
        end = None
        if contract.ends_on is not None and contract.state == "active":
            term_end, _deadline, decision = contract_term(contract, terms, today, decisions)
            auto = terms.renewal == RenewalType.AUTO and decision is None
            # The board renewed it by hand: it runs on, until its new end is recorded.
            renewed = decision is not None and decision.decision == RenewalChoice.RENEW
            if term_end < today and not auto and not renewed:
                end = term_end
        elif contract.state == "discarded":
            end = timezone.localdate(contract.created_at)
        previous = out.get(terms.document_id, datetime.date.min)
        # One document for several contracts: the latest end, and none while any runs.
        out[terms.document_id] = None if end is None or previous is None else max(previous, end)
    return {k: v for k, v in out.items() if v is not None}


def due(today: datetime.date | None = None) -> list[DueVersion]:
    """Versions past their retention period and not yet disposed of
    (held ones included, marked ``held``). Once per page and day (0.56.0: the
    dashboard and My items each asked); a write drops it."""
    from core import request_cache

    today = today or timezone.localdate()
    return list(request_cache.remember(f"retention.due:{today.isoformat()}", lambda: _due(today)))


def _due(today: datetime.date) -> list[DueVersion]:
    out: list[DueVersion] = []
    if keep_forever():
        return out  # kept by the board's choice (D127)
    with system_access("records retention: find due versions"):
        holds = list(active_holds())
        pending = {
            item.version_id: item.request
            for item in DisposalRequestItem.objects.filter(
                request__decision__isnull=True
            ).select_related("request")
        }
        disposed = set(DocumentDisposal.objects.values_list("version_id", flat=True))
        # D120: a version pinned as a vote's document is part of the vote
        # record (append-only by rule): never due.
        from governance.vote_documents import protected_version_ids

        disposed |= protected_version_ids()
        contract_ends, linked = None, set()
        kept = {}
        for category, _label, _basis, _d in RECORDS_SCHEDULE:
            years = keep_years(category)
            if years > 0:
                kept[category] = years
        # Every version ever stored (disposed ones too) decides which are
        # superseded and when; only those not disposed of can be due. One
        # query for every category (0.54.0), grouped below.
        documents = Document.objects.unscoped("retention").filter(category__in=list(kept))
        by_category: dict[str, dict[int, list[DocumentVersion]]] = {}
        # The first signed file of a signing with a copy without its certificate
        # page (D-ONE-SHEET-UPLOADS) is not an old version: Verify needs both.
        twin = Exists(SignedCopy.objects.filter(signed__version_id=OuterRef("pk")))
        for v in (
            DocumentVersion.objects.filter(document__in=documents)
            .annotate(twin=twin)
            .select_related("document")
            .order_by("document_id", "number")
        ):
            by_category.setdefault(v.document.category, {}).setdefault(v.document_id, []).append(v)
        for category, _label, basis, _d in RECORDS_SCHEDULE:
            years = kept.get(category, 0)
            if years <= 0:
                continue
            by_doc = by_category.get(category, {})
            if basis == AFTER_CONTRACT_END and contract_ends is None:
                contract_ends = _contract_ends(today)
                linked = set(
                    ContractTerms.objects.filter(document__isnull=False).values_list(
                        "document_id", flat=True
                    )
                )
            for doc_versions in by_doc.values():
                document = doc_versions[0].document
                starts = _starts(document, doc_versions, basis, contract_ends, linked)
                for v, start in starts:
                    if start is None or v.pk in disposed:
                        continue
                    until = plus_years(start, years)
                    if until <= today:
                        out.append(
                            DueVersion(
                                v,
                                document,
                                basis,
                                years,
                                until,
                                held=_held(document, holds),
                                pending=pending.get(v.pk),
                            )
                        )
    return sorted(out, key=lambda d: (d.kept_until, d.document.title, d.version.number))


def _starts(document, versions, basis, contract_ends, linked):
    """(version, the day its retention period starts or None) pairs, for
    every stored version of one document."""
    numbers = {v.number: v.uploaded_at for v in versions}
    doc_date = document.dated_on or timezone.localdate(document.created_at)
    if basis == AFTER_CONTRACT_END:
        if document.pk in (contract_ends or {}):
            return [(v, contract_ends[document.pk]) for v in versions]
        # Not linked to a contract's terms at all: from its date. Linked but
        # the contract still runs: not yet.
        return [(v, None if document.pk in linked else doc_date) for v in versions]
    if basis == AFTER_DATE:
        return [(v, doc_date) for v in versions]
    out = []
    for v in versions:
        if v.pk == document.current_version_id or v.number + 1 not in numbers or v.twin:
            out.append((v, None))
        else:
            out.append((v, timezone.localdate(numbers[v.number + 1])))
    return out


def preview(today=None) -> dict:
    items = due(today)
    return {
        "ready": [d for d in items if not d.held and d.pending is None],
        "pending": [d for d in items if not d.held and d.pending is not None],
        "held": [d for d in items if d.held],
    }


def pending_requests():
    return (
        DisposalRequest.objects.filter(decision__isnull=True)
        .select_related("proposed_by")
        .prefetch_related("items__version__document")
    )


# --- Legal holds -------------------------------------------------------------------------


def place_hold(*, document=None, category: str = "", reason: str, actor, request=None):
    require(actor, PERMISSION)
    reason = " ".join((reason or "").split())[:300]
    if not reason:
        raise RetentionError("Say why the hold is needed (a claim, a dispute, an audit).")
    if (document is None) == (not category):
        raise RetentionError("Choose one document or one category.")
    if category and category not in Category.values:
        raise RetentionError("Choose a category.")
    with transaction.atomic():
        lock(LegalHold, 0)  # serialized with a disposal being carried out (Aikido #35)
        hold = LegalHold.objects.create(
            document=document, category=category or "", reason=reason, placed_by=actor
        )
        record_event(
            "records.hold_placed",
            actor=actor,
            request=request,
            target=hold,
            metadata={
                "hold_id": hold.pk,
                "document_id": document.pk if document else None,
                "category": category or None,
            },
        )
    return hold


def release_hold(hold: LegalHold, *, reason: str, actor, request=None):
    require(actor, PERMISSION)
    reason = " ".join((reason or "").split())[:300]
    if not reason:
        raise RetentionError("Say why the hold can end.")
    from django.db import IntegrityError

    try:
        with transaction.atomic():
            release = LegalHoldRelease.objects.create(hold=hold, reason=reason, released_by=actor)
            record_event(
                "records.hold_released",
                actor=actor,
                request=request,
                target=hold,
                metadata={"hold_id": hold.pk},
            )
    except IntegrityError as exc:
        raise RetentionError("This hold has already been released.") from exc
    return release


# --- Two-person disposal -------------------------------------------------------------------


def _require_fresh(request) -> None:
    """Disposing of records (proposing it, and confirming it) needs a fresh
    passkey or authenticator check (D168), as its approval rule says (D181)."""
    from core import approval_rules, fresh_mfa

    if approval_rules.fresh_on(RULE):
        fresh_mfa.require(request, error=RetentionError, seconds=approval_rules.fresh_seconds(RULE))


RULE = "records.dispose"  # its approval rule (D181, core.approval_rules)

SEPARATELY = (
    "Propose these files separately: together, no other board member could confirm them all, "
    "because some are about a board member's own matter."
)
OWN_MATTER = (
    "One of these files is withheld from you because it is about your own matter: another board "
    "member proposes and confirms its disposal. You may decline it."
)


def own_matter_ids(user, *, read: dict | None = None) -> set[int]:
    """The documents withheld from this member as their own matter whose disposal is another
    board member's to propose and confirm (D65, #590). Never one that would be stuck: where
    too few other members may see it, as with a sole board member, it is theirs as before.
    ``read`` keeps what is withheld from each member while several are asked about."""
    from core import approval_rules, sole_board
    from documents.models import packets_with_recused_copy_document_ids
    from documents.own_matters import with_signed_copies, withheld_as_own_matter
    from governance import agenda

    read = {} if read is None else read

    def withheld(who) -> set[int]:
        if who.pk in read:
            return read[who.pk]
        packets = packets_with_recused_copy_document_ids(who).values_list("document_id", flat=True)
        read[who.pk] = withheld_as_own_matter(who) | with_signed_copies(set(packets))
        return read[who.pk]

    if user is policy.SYSTEM or user is None:
        return set()
    mine = withheld(user)
    if not mine or sole_board.applies(user):
        return set()
    others = [
        withheld(p.user)
        for p in agenda.serving_people()
        if p.user is not None and p.user.pk != user.pk and policy.can(p.user, PERMISSION)
    ]
    needed = 2 if approval_rules.needs_second(RULE) else 1
    return {pk for pk in mine if sum(pk not in theirs for theirs in others) >= needed}


def _refuse_stuck(actor, versions) -> None:
    """Files about different members' own matters, proposed together, could leave nobody to
    confirm them all (#590): they are proposed one at a time then."""
    from core import approval_rules
    from governance import agenda

    wanted = {v.document_id for v in versions}
    if len(wanted) < 2 or not approval_rules.needs_second(RULE):
        return
    read: dict = {}
    others = [
        wanted & own_matter_ids(p.user, read=read)
        for p in agenda.serving_people()
        if p.user is not None and p.user.pk != actor.pk and policy.can(p.user, PERMISSION)
    ]
    if others and all(others):
        raise RetentionError(SEPARATELY)


def _refuse_own_matter(actor, versions, action: str, request) -> None:
    from core import conflicts

    mine = own_matter_ids(actor)
    found = next((v for v in versions if v.document_id in mine), None) if mine else None
    if found is not None:
        conflicts.audit_refusal(
            actor, found.document, area="records retention", action=action, request=request
        )
        raise RetentionError(OWN_MATTER)


def propose(version_ids, *, reason: str, actor, request=None, today=None) -> DisposalRequest:
    require(actor, PERMISSION)
    _require_fresh(request)
    reason = " ".join((reason or "").split())[:300]
    if not reason:
        raise RetentionError("Give a reason (for example the retention schedule's resolution).")
    if keep_forever():
        raise RetentionError(KEPT_FOREVER)
    wanted = {int(v) for v in version_ids}
    if not wanted:
        raise RetentionError("Choose at least one file.")
    ready = {d.version.pk: d for d in preview(today)["ready"]}
    missing = wanted - set(ready)
    if missing:
        raise RetentionError(
            "Some chosen files are not due, are under a legal hold, or already wait for a "
            "second board member. Reload the page and choose again."
        )
    chosen = [ready[pk].version for pk in sorted(wanted)]
    _refuse_own_matter(actor, chosen, "propose", request)
    _refuse_stuck(actor, chosen)
    with transaction.atomic():
        req = DisposalRequest.objects.create(reason=reason, proposed_by=actor)
        for pk in sorted(wanted):
            DisposalRequestItem.objects.create(request=req, version=ready[pk].version)
        record_event(
            "records.disposal_proposed",
            actor=actor,
            request=request,
            target=req,
            metadata={"request_id": req.pk, "files": len(wanted)},
        )
        from core import approval_rules

        if approval_rules.starter_may_approve(RULE):
            # One board member, taking effect after the rule's notice (any
            # board member may cancel; another may confirm it sooner).
            approval_rules.propose(
                RULE,
                DELAYED_KIND,
                actor=actor,
                request=request,
                target=req,
                summary=f"Dispose of {len(wanted)} file{'s' if len(wanted) != 1 else ''} past "
                "the retention period",
                approvals_needed=0,
            )
    return req


def decide(req: DisposalRequest, *, approve: bool, note: str = "", actor, request=None, today=None):
    """Confirm (a board member other than the proposer) or decline (anyone
    on the board, the proposer included: a withdrawal). Returns the number
    of files disposed of."""
    from core import approval_rules, delayed

    require(actor, PERMISSION)
    if approve:
        _refuse_own_matter(
            actor,
            [i.version for i in req.items.select_related("version__document")],
            "confirm",
            request,
        )
        _require_fresh(request)
    note = " ".join((note or "").split())[:300]
    alone = ""
    if approve and req.proposed_by_id == getattr(actor, "pk", None):
        pending = delayed.open_for(req, DELAYED_KIND)
        alone = approval_rules.fallback(RULE, actor, request, started_at=req.proposed_at)
        if alone:
            pass
        elif pending is not None and (
            (st := delayed.state(pending)).effective_at is None or st.effective_at > timezone.now()
        ):
            raise RetentionError(
                "Your proposal takes effect on "
                f"{delayed.when(st.effective_at)} unless a board member cancels it; another "
                "board member may confirm it sooner."
            )
        else:
            # The row set to one board member, its notice over (or none): the
            # proposer confirms alone with a fresh check, recorded by name and
            # emailed to the board, as at the other sites (0.87.0 review, B4).
            alone = approval_rules.starter_alone(
                RULE,
                actor,
                request,
                is_starter=True,
                started_at=req.proposed_at,
                error=RetentionError,
                words="A different board member must confirm a disposal you proposed.",
            )
            if not alone:
                raise RetentionError(
                    approval_rules.refusal(
                        RULE, "A different board member must confirm a disposal you proposed."
                    )
                )
    if approve and keep_forever():
        raise RetentionError(KEPT_FOREVER + " Decline this proposal instead.")
    from django.db import IntegrityError

    disposed = skipped = 0
    try:
        with transaction.atomic():
            # Append-only: an advisory lock, never a row lock (core.locks).
            lock(DisposalRequest, req.pk)
            req = DisposalRequest.objects.get(pk=req.pk)
            DisposalDecision.objects.create(
                request=req, approved=approve, note=note, decided_by=actor
            )
            pending = delayed.open_for(req, DELAYED_KIND)
            if pending is not None:
                delayed.cancel(
                    pending,
                    actor=actor,
                    request=request,
                    note="Confirmed by a board member." if approve else "Declined.",
                    _system=True,
                )
            if approve:
                if alone:
                    approval_rules.record_alone(
                        RULE, actor, request, "records.disposal", req, basis=alone
                    )
                disposed, skipped = _carry_out(req, actor, today)
                record_event(
                    "records.disposal_confirmed",
                    actor=actor,
                    request=request,
                    target=req,
                    metadata={"request_id": req.pk, "disposed": disposed, "skipped": skipped},
                )
            else:
                record_event(
                    "records.disposal_declined",
                    actor=actor,
                    request=request,
                    target=req,
                    metadata={"request_id": req.pk},
                )
    except IntegrityError as exc:
        raise RetentionError("This disposal has already been decided.") from exc
    return disposed


def _carry_out(req: DisposalRequest, actor, today=None) -> tuple[int, int]:
    """Dispose of the request's files that are still due (re-checked now: a
    hold placed or a rule changed since the proposal stops that file)."""
    disposed = skipped = 0
    # One lock with place_hold (Aikido #35): a hold placed while this runs
    # waits for it, and one committed first is seen by due() below.
    lock(LegalHold, 0)
    items = list(req.items.select_related("version__document"))
    still_due = {d.version.pk: d for d in due(today) if not d.held}
    done = []
    for item in items:
        d = still_due.get(item.version_id)
        if d is None:
            skipped += 1
            continue
        _dispose(d, req, actor)
        done.append(d)
        disposed += 1
    if done:
        _certify(req, done, actor)  # the disposal's summary record (D109)
    return disposed, skipped


# --- Delayed with notice (D111) -----------------------------------------------------------

DELAYED_KIND = "records.disposal"


def _apply_delayed(action) -> str:
    lock(DisposalRequest, int(action.target_id))  # as decide() does (core.locks)
    req = DisposalRequest.objects.filter(pk=int(action.target_id)).first()
    if req is None:
        return "The disposal request no longer exists."
    if DisposalDecision.objects.filter(request=req).exists():
        return "The disposal had already been decided."
    if keep_forever():
        return KEPT_FOREVER
    mine = own_matter_ids(req.proposed_by)
    if mine and req.items.filter(version__document_id__in=mine).exists():
        # Since the proposal: their word alone no longer disposes of it (#590).
        return "A record became the proposer's own matter: another board member confirms it."
    DisposalDecision.objects.create(
        request=req,
        approved=True,
        note="Took effect after the 7-day notice to the board.",
        decided_by=req.proposed_by,
    )
    disposed, skipped = _carry_out(req, req.proposed_by)
    record_event(
        "records.disposal_confirmed",
        actor=None,
        target=req,
        metadata={"request_id": req.pk, "disposed": disposed, "skipped": skipped},
    )
    return ""


def _cancel_delayed(action, actor) -> None:
    lock(DisposalRequest, int(action.target_id))  # as decide() does (core.locks)
    req = DisposalRequest.objects.filter(pk=int(action.target_id)).first()
    if req is None or DisposalDecision.objects.filter(request=req).exists():
        return
    DisposalDecision.objects.create(
        request=req, approved=False, note="Canceled during the notice period.", decided_by=actor
    )
    record_event(
        "records.disposal_declined", actor=actor, target=req, metadata={"request_id": req.pk}
    )


def _url_delayed(action) -> str:
    from django.urls import reverse

    return reverse("records_retention") + f"#request-{action.target_id}"


def register_delayed() -> None:
    from core import delayed

    delayed.register(
        DELAYED_KIND,
        delayed.Handler(
            apply=_apply_delayed,
            url=_url_delayed,
            area="Records retention",
            on_cancel=_cancel_delayed,
            rule_key=RULE,
        ),
    )


def manifest_hash(manifest: list) -> str:
    """SHA-256 over the manifest, one line per file, sorted (D109)."""
    import hashlib

    lines = sorted("|".join(str(v) for v in row) for row in manifest)
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def _certify(req: DisposalRequest, done: list[DueVersion], actor) -> DisposalCertificate:
    """The disposal's summary record (D109): kinds, count, dates, approvers
    and the manifest's hash. Never a title or a file name."""
    manifest = [
        [
            d.version.pk,
            d.document.pk,
            d.document.category,
            d.version.sha256,
            d.kept_until.isoformat(),
        ]
        for d in done
    ]
    by_category: dict[str, int] = {}
    for d in done:
        by_category[d.document.category] = by_category.get(d.document.category, 0) + 1
    return DisposalCertificate.objects.create(
        request=req,
        files=len(done),
        by_category=by_category,
        earliest_kept_until=min(d.kept_until for d in done),
        latest_kept_until=max(d.kept_until for d in done),
        proposed_by=req.proposed_by,
        confirmed_by=actor,
        manifest=manifest,
        manifest_sha256=manifest_hash(manifest),
    )


def verify(certificate: DisposalCertificate) -> bool:
    """The stored manifest still matches its hash and the versions' own
    checksums (version rows are never changed)."""
    if manifest_hash(certificate.manifest) != certificate.manifest_sha256:
        return False
    with system_access("records retention: verify a certificate"):
        sums = dict(
            DocumentVersion.objects.filter(
                pk__in=[row[0] for row in certificate.manifest]
            ).values_list("pk", "sha256")
        )
    return all(sums.get(row[0]) == row[3] for row in certificate.manifest)


def _dispose(d: DueVersion, req: DisposalRequest, actor) -> None:
    version = d.version
    DocumentDisposal.objects.create(
        version=version,
        document=d.document,
        request=req,
        category=d.document.category,
        basis=d.basis,
        years=d.years,
        kept_until=d.kept_until,
        reason=req.reason,
        proposed_by=req.proposed_by,
        confirmed_by=actor,
    )
    # Pages drawn of it for placing signatures go with it (D-ESIGN-PLACE).
    # Each draft is locked before its pages, as sending one does.
    drafts = SigningDraft.objects.select_for_update().filter(version=version).order_by("pk")
    SigningDraft.objects.filter(pk__in=[d.pk for d in drafts]).delete()
    # The file goes once the record is committed, so a file is never removed
    # without its record; if the file store refuses then, the nightly scan
    # removes it.
    name, storage = version.file.name, version.file.storage
    if name:
        transaction.on_commit(lambda: _remove_file(storage, name))
    with system_access("archive fully disposed document"):
        remaining = (
            DocumentVersion.objects.filter(document=d.document)
            .exclude(pk__in=DocumentDisposal.objects.values("version_id"))
            .exists()
        )
        if not remaining and not d.document.archived:
            Document.objects.unscoped("archive disposed").filter(pk=d.document.pk).update(
                archived=True
            )


def hold_disposals() -> None:
    """Until the caller's transaction ends, no disposal is carried out: what
    it reads about a version (disposed or not) and pins stays true."""
    lock(LegalHold, 0)


def _remove_file(storage, name: str) -> bool:
    try:
        if storage.exists(name):
            storage.delete(name)
            return True
    except Exception as exc:  # the file store's own errors are not OSError
        log.warning("records_retention.file_delete_failed", extra={"exc_type": type(exc).__name__})
    return False


def scan(today=None) -> RetentionScan:
    """The nightly check (SYSTEM): count what is due and held, remove any
    file a recorded disposal left behind, tell the board when more is due
    than at the last check."""
    from django.conf import settings
    from django.urls import reverse

    items = due(today)  # empty while the board keeps everything forever (D127)
    ready = sum(1 for d in items if not d.held)
    held = sum(1 for d in items if d.held)
    removed = 0
    with system_access("records retention: leftover files"):
        # Every disposal, however old: a file is gone only once its deletion worked.
        for disposal in DocumentDisposal.objects.select_related("version"):
            name = disposal.version.file.name
            if not name:
                continue
            with uploading():  # a move of the file store waits, or this waits for it (#558)
                delete_kept_copy(name)  # the one a file move left, had its deletion failed
                if _remove_file(disposal.version.file.storage, name):
                    removed += 1
        last = RetentionScan.objects.first()
    with transaction.atomic():
        row = RetentionScan.objects.create(due=ready, held=held, files_removed=removed)
        record_event(
            "records.retention_scan",
            actor=None,
            target=row,
            metadata={"due": ready, "held": held, "removed": removed},
        )
    if ready and (last is None or ready > last.due):
        from comms.notify import mail_board
        from community.services import board_emails

        body = (
            f"{ready} file{'s are' if ready != 1 else ' is'} past the retention period in the "
            f"document library. Nothing has been removed.\n\nWhat to do: {disposal_steps()}\n\n"
            f"{settings.PORTAL_BASE_URL}{reverse('records_retention')}\n\n-- \n{settings.SITE_NAME}"
        )
        mail_board(
            board_emails(),
            subject=(f"Records: {ready} file{'s' if ready != 1 else ''} past the retention period"),
            body=body,
            area="Records",
        )
    return row


def disposal_steps() -> str:
    """How files past their period are removed under today's Approval rules."""
    from core import approval_rules

    first = "a board member proposes removing them on the retention page"
    if approval_rules.needs_second(RULE):
        return f"{first}, and a second board member confirms."
    hours = approval_rules.wait_hours(RULE)
    if not hours:
        return f"{first}."
    wait = approval_rules.show_value(approval_rules.REGISTRY[RULE], approval_rules.WAIT, hours)
    return f"{first}. It takes effect after a wait of {wait}, unless a board member cancels it."


def my_items(user, today=None) -> list:
    from django.urls import reverse

    from core.my_items import Item

    if not policy.can(user, PERMISSION):
        return []
    out = []
    p = preview(today)
    waiting = [r for r in pending_requests() if r.proposed_by_id != user.pk]
    own = own_matter_ids(user) if p["ready"] or waiting else set()
    if n := sum(d.document.pk not in own for d in p["ready"]):
        out.append(
            Item(
                "Records retention",
                f"{n} file{'s' if n != 1 else ''} past the retention period",
                f"Review them: {disposal_steps()}",
                reverse("records_retention"),
                "info",
                nav="records_retention",
                icon="clock",
            )
        )
    from core import delayed

    for req in waiting:
        if any(i.version.document_id in own for i in req.items.all()):
            continue  # another member's to confirm (#590)
        if delayed.open_for(req, DELAYED_KIND) is not None:
            continue  # in the board's notices (core.delayed.board_items)
        n = len(req.items.all())
        why = reason_shown(req, openable(user, [i.version.document for i in req.items.all()]))
        out.append(
            Item(
                "Records retention",
                f"Confirm disposal of {n} file{'s' if n != 1 else ''}",
                f"Proposed {req.proposed_at:%b %-d}: {why[:80]}",
                reverse("records_retention") + f"#request-{req.pk}",
                "warning",
                timezone.localdate(req.proposed_at),
                nav="records_retention",
                icon="clock",
            )
        )
    return out


def reason_shown(req, can_open) -> str:
    """Why these files were proposed; not told where the member may not open one of them
    (``can_open``, from ``openable``), since the words may name it."""
    if all(i.version.document_id in can_open for i in req.items.all()):
        return req.reason
    return "Not shown: it covers a document you can't open"


def holds_for(document) -> list[LegalHold]:
    return list(active_holds().filter(Q(document=document) | Q(category=document.category)))
