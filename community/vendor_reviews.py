"""Community vendor reviews (D140): every change goes through here.

Services take an explicit ``actor`` and call ``core.policy.require()``.
Reads for pages go through each model's ``for_user``. Audit events carry ids
and counts only (never a name, a review's words, a reason or a reporter).

Nothing a resident writes is visible before a board member decides it; the
board member is never the writer or a member of the writer's household
(``core.conflicts``, D65); the manager sees the queue and decides nothing.
"""

from __future__ import annotations

import datetime
import difflib
import re

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.core.validators import URLValidator
from django.db import transaction
from django.db.models import Avg, Case, Count, F, FloatField, Q, Value, When
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from community import rules
from community.models import (
    CommunityVendor,
    Lot,
    ReportDecision,
    ReviewDecision,
    ReviewReport,
    ReviewRevision,
    ReviewWithdrawal,
    VendorMerge,
    VendorMergeMember,
    VendorReview,
    VendorTrade,
)
from community.models_vendor_reviews import (
    DECISION_REASON_MAX,
    MAX_REVISIONS,
    REPORT_REASON_MAX,
    REVIEW_TEXT_MAX,
    REVIEW_TEXT_MIN,
)
from core import conflicts, policy
from core.scoping import internal, system_access

State = VendorReview.State

GUIDELINES = (
    "Write about your own first-hand experience, honestly.",
    "No personal attacks: describe the work, not the people.",
    "No private information about anyone (phone numbers, home addresses, license plates).",
    "Nothing about neighbors.",
    "Photos of the work only. No people, no house numbers, no neighbors' homes or property.",
)
PAGE_SIZE = 20


class ReviewError(ValueError):
    """A refusal whose message is safe to show."""


# --- Small helpers ---


def association_name() -> str:
    """The association's name from the community settings (never hard-coded)."""
    from community.models import CommunityProfile

    return CommunityProfile.get().legal_name


def clean_text(value: str, *, limit: int) -> str:
    """Plain text: control characters out, whitespace tidied, newlines kept."""
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", value or "").replace("\r\n", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:limit]


def _one_line(value: str, limit: int) -> str:
    return re.sub(r"\s+", " ", clean_text(value, limit=limit * 2)).strip()[:limit]


_URL = URLValidator(schemes=["http", "https"])


def clean_website(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    if "://" not in value:
        value = "https://" + value
    try:
        _URL(value)
    except Exception as exc:
        raise ReviewError("The website must be a web address starting with http or https.") from exc
    return value[:200]


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).strip()


_NOISE = {"llc", "inc", "co", "company", "the", "and", "services", "service", "corp", "ltd"}


def _key(name: str) -> str:
    return " ".join(w for w in _norm(name).split() if w not in _NOISE) or _norm(name)


def writer_lots(user) -> list[Lot]:
    """The homes this person may write a review from (a current home)."""
    roles = policy.roles_for(user)
    ids = roles.owned_lot_ids | roles.authorized_lot_ids | roles.tenant_lot_ids
    if not ids:
        return []
    with system_access("vendor reviews: the writer's homes"):
        return sorted(Lot.objects.filter(pk__in=ids), key=lambda lot: lot.sort_key)


DEFAULT_TRADES = (
    "Landscaping",
    "Plumbing",
    "HVAC",
    "Roofing",
    "Electrical",
    "Painting",
    "Cleaning",
    "Pest control",
    "Handyman",
    "Other",
)


def ensure_default_trades() -> None:
    """The starting list of trades (the migration adds it too); a demo reseed
    or a test database that was emptied gets it back here."""
    with system_access("vendor reviews: the starting trades"):
        for order, name in enumerate(DEFAULT_TRADES, start=1):
            VendorTrade.objects.get_or_create(name=name, defaults={"sort": order * 10})


def active_trades() -> list[VendorTrade]:
    return list(VendorTrade.objects.filter(active=True))


def is_staff_view(user) -> bool:
    return policy.can(user, "vendor_review.queue")


def feature_on() -> bool:
    from core import features

    return features.enabled("vendor_reviews")


# --- Reading ---


def _stats_annotations():
    approved = Q(reviews__state=State.APPROVED)
    return {
        "review_count": Count("reviews", filter=approved),
        "average_rating": Avg("reviews__shown_revision__rating", filter=approved),
        "hire_again_share": Avg(
            Case(
                When(reviews__shown_revision__hire_again=True, then=Value(100.0)),
                default=Value(0.0),
                output_field=FloatField(),
            ),
            filter=approved,
        ),
    }


def directory(user, *, q: str = "", trade: int | None = None, rating: int | None = None):
    """Vendors with an approved review (what everyone reads), with their average
    rating, count and share who would hire again; filtered by trade, a minimum
    average rating and a search of names (aliases from merges too) and trades."""
    qs = (
        CommunityVendor.objects.for_user(user)
        .with_public_reviews()
        .select_related("trade")
        .annotate(**_stats_annotations())
    )
    q = _one_line(q, 80)
    if q:
        qs = qs.filter(search_q(q))
    if trade:
        qs = qs.filter(trade_id=trade)
    if rating:
        qs = qs.filter(average_rating__gte=rating)
    return qs.order_by("-review_count", "name")


def search_q(q: str) -> Q:
    """Name, trade, service area or the name of an entry merged into it (an
    alias, also through a chain of merges). The alias roots are found first, so
    no join multiplies the review counts."""
    parents = _parents()
    aliased = CommunityVendor.objects.unscoped("alias search").filter(
        merged_into__isnull=False, name__icontains=q
    )
    roots = {_root_id(pk, parents) for pk in aliased.values_list("pk", flat=True)}
    return (
        Q(name__icontains=q)
        | Q(trade__name__icontains=q)
        | Q(service_area__icontains=q)
        | Q(pk__in=roots)
    )


def vendor_with_stats(user, pk: int) -> CommunityVendor | None:
    return (
        CommunityVendor.objects.for_user(user)
        .select_related("trade", "association_vendor")
        .annotate(**_stats_annotations())
        .filter(pk=pk)
        .first()
    )


def public_reviews(vendor: CommunityVendor, user):
    """The approved reviews of one vendor, newest first, with their shown version."""
    return (
        VendorReview.objects.for_user(user)
        .filter(vendor=vendor, state=State.APPROVED)
        .select_related("shown_revision", "lot", "author__person")
        .order_by("-shown_revision__created_at", "-id")
    )


def aliases(vendor: CommunityVendor) -> list[str]:
    """Names of the entries merged into this vendor, also through a chain of
    merges (search finds them)."""
    parents = _parents()
    ids = [pk for pk in parents if pk != vendor.pk and _root_id(pk, parents) == vendor.pk]
    if not ids:
        return []
    return list(
        CommunityVendor.objects.unscoped("aliases of a merged vendor")
        .filter(pk__in=ids)
        .order_by("name")
        .values_list("name", flat=True)
    )


def similar_vendors(user, name: str, trade_id=None, limit: int = 5) -> list[CommunityVendor]:
    """Close name matches among vendors this person can see ("Did you mean...?")."""
    target = _key(name)
    if not target:
        return []
    out = []
    pool = CommunityVendor.objects.for_user(user).with_public_reviews().select_related("trade")
    for v in pool:
        names = [v.name, *aliases(v)]
        best = 0.0
        for n in names:
            k = _key(n)
            if not k:
                continue
            ratio = difflib.SequenceMatcher(None, target, k).ratio()
            if target in k or k in target:
                ratio = max(ratio, 0.9)
            best = max(best, ratio)
        if best >= 0.72:
            out.append((best, v))
    out.sort(key=lambda t: -t[0])
    return [v for _r, v in out[:limit]]


def suggestions(user, q: str, limit: int = 8) -> list[dict]:
    """Type-ahead rows: name and trade only (public business information)."""
    q = _one_line(q, 80)
    if len(q) < 2 or not policy.can(user, "vendor_review.view"):
        return []
    rows = directory(user, q=q)[:limit]
    return [
        {
            "id": v.pk,
            "name": v.name,
            "trade": v.trade.name,
            "url": reverse("vendor_review_write") + f"?vendor={v.pk}",
        }
        for v in rows
    ]


@internal("vendor reviews: service")
def writer_label(review: VendorReview, viewer) -> str:
    """Who wrote it, as this viewer reads it: the writer's choice for residents,
    always the name and home for the board and the manager."""
    revision = review.shown_revision or review.latest_revision
    latest = review.latest_revision
    # BUG-004: withdrawing the name takes effect at once, before (and
    # whatever) the board decides on the edit; showing it waits for approval.
    named = bool(revision and revision.show_identity) and not (
        latest is not None and not latest.show_identity
    )
    if not (named or policy.can(viewer, "vendor_review.queue") or review.author_id == viewer.pk):
        return "A homeowner"
    person = getattr(review.author, "person", None)
    name = person.display_name if person else "A homeowner"
    return f"{name}, {review.lot.label}"


def my_reviews(user):
    return (
        VendorReview.objects.for_user(user)
        .filter(author=user)
        .select_related("vendor", "latest_revision", "shown_revision", "lot")
        .order_by("-created_at", "-id")
    )


def decision_of(revision, user=None):
    """The board's decision on one version, or None (read through the model's
    own manager: its reverse accessor is scoped). With ``user``, read as that
    person (the writer reads their own, the board and manager all); without,
    for the services' own checks."""
    if revision is None:
        return None
    if user is not None:
        return ReviewDecision.objects.for_user(user).filter(revision=revision).first()
    return ReviewDecision.objects.unscoped("a version's decision").filter(revision=revision).first()


def revision_rows(user, review: VendorReview):
    """Every version of a review with its decision, for the writer and the board."""
    rows = []
    for rev in ReviewRevision.objects.for_user(user).filter(review=review).order_by("number"):
        rows.append((rev, decision_of(rev, user)))
    return rows


# --- Queue ---


def awaiting_decision(user):
    """Reviews waiting on the board: whose newest version has no decision yet
    (new reviews, edits of approved reviews, resubmitted declined ones) or that
    have a photo no one has decided, oldest first."""
    if not policy.can(user, "vendor_review.queue"):
        return VendorReview.objects.for_user(user).none()
    from community.models import ReviewPhoto

    photo_reviews = (
        ReviewPhoto.objects.for_user(user)
        .filter(state=ReviewPhoto.State.PENDING)
        .values("review_id")
    )
    text_waiting = Q(latest_revision__isnull=False, latest_revision__decision__isnull=True) & ~Q(
        latest_revision_id=F("shown_revision_id")
    )
    return (
        VendorReview.objects.for_user(user)
        .filter(state__in=[State.PENDING, State.APPROVED])
        .filter(text_waiting | Q(pk__in=photo_reviews))
        .select_related("vendor", "vendor__trade", "latest_revision", "shown_revision", "lot")
        .order_by("latest_revision__created_at", "id")
    )


def text_waiting(review: VendorReview) -> bool:
    """The review's newest version has no decision yet."""
    return (
        review.latest_revision_id is not None
        and review.latest_revision_id != review.shown_revision_id
        and decision_of(review.latest_revision) is None
    )


def open_reports(user):
    """Approved reviews reported by residents, with no board decision yet."""
    if not policy.can(user, "vendor_review.queue"):
        return VendorReview.objects.for_user(user).none()
    return (
        VendorReview.objects.for_user(user)
        .filter(state=State.APPROVED, reports__isnull=False, reports__decision__isnull=True)
        .select_related("vendor", "shown_revision", "lot")
        .distinct()
        .order_by("id")
    )


def reports_for(review: VendorReview, user, *, open_only=True):
    """A review's reports as this person reads them (board and manager: all)."""
    qs = ReviewReport.objects.for_user(user).filter(review=review)
    if open_only:
        qs = qs.filter(decision__isnull=True)
    return qs.select_related("by")


def is_new_business(review: VendorReview) -> bool:
    """The first review waiting for a business no one has reviewed yet."""
    from core import request_cache

    def reviewed() -> bool:
        return (
            VendorReview.objects.unscoped("new business check")
            .filter(vendor_id=review.vendor_id, state=State.APPROVED)
            .exists()
        )

    return not request_cache.remember(f"vendor_reviews.reviewed:{review.vendor_id}", reviewed)


# --- Writing ---


def _check_fields(*, rating, work_kind, worked_on, cost_band, text, hire_again):
    if rating not in (1, 2, 3, 4, 5):
        raise ReviewError("Choose a rating from 1 to 5.")
    work_kind = _one_line(work_kind, 120)
    if not work_kind:
        raise ReviewError("Say what type of work was done.")
    first = timezone.localdate().replace(day=1)
    if not isinstance(worked_on, datetime.date) or worked_on.replace(day=1) > first:
        raise ReviewError("The month of the work cannot be in the future.")
    if worked_on.year < first.year - 15:
        raise ReviewError("That work was too long ago to review.")
    if cost_band not in {c for c, _ in ReviewRevision.CostBand.choices}:
        raise ReviewError("Choose one of the cost ranges, or leave it blank.")
    text = clean_text(text, limit=REVIEW_TEXT_MAX)
    if len(text) < REVIEW_TEXT_MIN:
        raise ReviewError(f"Tell us a little more: at least {REVIEW_TEXT_MIN} characters.")
    if not isinstance(hire_again, bool):
        raise ReviewError("Say whether you would hire them again.")
    return work_kind, worked_on.replace(day=1), text


def _new_revision(review, number, **f) -> ReviewRevision:
    rev = ReviewRevision.objects.create(
        review=review,
        number=number,
        rating=f["rating"],
        work_kind=f["work_kind"],
        worked_on=f["worked_on"],
        cost_band=f["cost_band"],
        text=f["text"],
        hire_again=f["hire_again"],
        show_identity=bool(f["show_identity"]),
    )
    review.latest_revision = rev
    review.save(update_fields=["latest_revision"])
    return rev


def _rate_limit(actor) -> None:
    limit = int(rules.rule("vendor_reviews.per_day") or 3)
    since = timezone.now() - datetime.timedelta(hours=24)
    used = (
        VendorReview.objects.unscoped("rate limit")
        .filter(author=actor, created_at__gte=since)
        .count()
    )
    if used >= limit:
        raise ReviewError(
            f"You have already written {used} reviews today. Please try again tomorrow."
        )


def create_vendor(*, actor, name, trade, phone="", website="", service_area="") -> CommunityVendor:
    policy.require(actor, "vendor_review.write")
    name = _one_line(name, 120)
    if not name:
        raise ReviewError("Enter the business's name.")
    if not isinstance(trade, VendorTrade) or not trade.active:
        raise ReviewError("Choose a trade from the list.")
    return CommunityVendor.objects.create(
        name=name,
        trade=trade,
        phone=_one_line(phone, 40),
        website=clean_website(website),
        service_area=_one_line(service_area, 120),
        created_by=actor,
    )


@transaction.atomic
@internal("vendor reviews: service")
def submit_review(
    *,
    actor,
    vendor: CommunityVendor | None,
    new_vendor: dict | None,
    lot: Lot,
    rating,
    work_kind,
    worked_on,
    cost_band="",
    text,
    hire_again,
    show_identity=False,
    request=None,
) -> VendorReview:
    """A new review (and, with ``new_vendor``, a new business) for the board."""
    policy.require(actor, "vendor_review.write")
    if lot not in writer_lots(actor):
        raise PermissionDenied("not your home")
    fields = _check_fields(
        rating=rating,
        work_kind=work_kind,
        worked_on=worked_on,
        cost_band=cost_band,
        text=text,
        hire_again=hire_again,
    )
    _rate_limit(actor)
    created_vendor = False
    if vendor is None:
        vendor = create_vendor(actor=actor, **(new_vendor or {}))
        created_vendor = True
    else:
        vendor = vendor.survivor()
        # Only a business this person may see (the directory) or made themselves.
        if not CommunityVendor.objects.for_user(actor).filter(pk=vendor.pk).exists():
            raise ReviewError("That business is not in the directory.")
    review = VendorReview.objects.create(
        vendor=vendor, original_vendor=vendor, author=actor, lot=lot, state=State.PENDING
    )
    work_kind, worked_on, text = fields
    _new_revision(
        review,
        1,
        rating=rating,
        work_kind=work_kind,
        worked_on=worked_on,
        cost_band=cost_band,
        text=text,
        hire_again=hire_again,
        show_identity=show_identity,
    )
    record_event(
        "vendor_review.submitted",
        actor=actor,
        request=request,
        target=review,
        metadata={
            "review_id": review.pk,
            "vendor_id": vendor.pk,
            "version": 1,
            "new_vendor": created_vendor,
        },
    )
    return review


@transaction.atomic
@internal("vendor reviews: service")
def edit_review(
    *,
    actor,
    review: VendorReview,
    rating,
    work_kind,
    worked_on,
    cost_band="",
    text,
    hire_again,
    show_identity=False,
    request=None,
) -> ReviewRevision:
    """A new version of one's own review. It waits for the board; an approved
    version stays shown meanwhile."""
    policy.require(actor, "vendor_review.write")
    review = VendorReview.objects.unscoped("edit own review").select_for_update().get(pk=review.pk)
    if review.author_id != actor.pk:
        raise PermissionDenied("not your review")
    if review.state not in (State.PENDING, State.APPROVED, State.DECLINED):
        raise ReviewError("This review can no longer be changed.")
    count = ReviewRevision.objects.unscoped("versions of a review").filter(review=review).count()
    if count >= MAX_REVISIONS:
        raise ReviewError(
            "This review has been changed too many times. Withdraw it and start again."
        )
    work_kind, worked_on, text = _check_fields(
        rating=rating,
        work_kind=work_kind,
        worked_on=worked_on,
        cost_band=cost_band,
        text=text,
        hire_again=hire_again,
    )
    rev = _new_revision(
        review,
        count + 1,
        rating=rating,
        work_kind=work_kind,
        worked_on=worked_on,
        cost_band=cost_band,
        text=text,
        hire_again=hire_again,
        show_identity=show_identity,
    )
    if review.state == State.DECLINED:
        review.state = State.PENDING
        review.save(update_fields=["state"])
    record_event(
        "vendor_review.submitted",
        actor=actor,
        request=request,
        target=review,
        metadata={
            "review_id": review.pk,
            "vendor_id": review.vendor_id,
            "version": rev.number,
            "new_vendor": False,
        },
    )
    return rev


@transaction.atomic
@internal("vendor reviews: service")
def withdraw(*, actor, review: VendorReview, request=None) -> None:
    """The writer withdraws their own review: hidden, the record kept."""
    policy.require(actor, "vendor_review.view")
    review = (
        VendorReview.objects.unscoped("withdraw own review").select_for_update().get(pk=review.pk)
    )
    if review.author_id != actor.pk:
        raise PermissionDenied("not your review")
    if review.state in (State.WITHDRAWN, State.HIDDEN):
        raise ReviewError("This review is already hidden.")
    ReviewWithdrawal.objects.create(review=review)
    review.state = State.WITHDRAWN
    review.save(update_fields=["state"])
    record_event(
        "vendor_review.withdrawn",
        actor=actor,
        request=request,
        target=review,
        metadata={"review_id": review.pk},
    )


# --- Moderation ---


def notify_writer(review: VendorReview, subject: str, line: str) -> None:
    from comms.notify import send_update
    from core.site_name import short_name

    user = review.author
    if not user.is_active or not user.email:
        return
    link = settings.PORTAL_BASE_URL + reverse("vendor_review_mine")
    body = (
        f"{line}\n\nSee your reviews (sign in to open them):\n{link}\n\n-- \n{settings.SITE_NAME}"
    )
    send_update({user.email}, subject=f"[{short_name()}] {subject}", body=body, link=link)


@internal("vendor reviews: service")
def decide(
    *, actor, review: VendorReview, approve: bool, reason: str = "", request=None, seen: str = ""
):
    """Approve or decline the newest version of a review (a decline needs a
    reason). ``seen``: the version (revision id) on the moderator's page; a
    newer one sent since is refused, never decided unread. Never one's own or
    one's household's review; never the manager."""
    policy.require(actor, "vendor_review.moderate")
    # Before the transaction, so the audited refusal stays (core.conflicts).
    conflicts.refuse(actor, review, area="vendor_review", action="decide", request=request)
    with transaction.atomic():
        return _decide(actor, review, approve, reason, request, seen)


def _decide(actor, review, approve, reason, request, seen=""):
    review = VendorReview.objects.unscoped("moderate").select_for_update().get(pk=review.pk)
    if review.state not in (State.PENDING, State.APPROVED) or review.latest_revision_id is None:
        raise ReviewError("This review is not waiting for a decision.")
    if seen and str(review.latest_revision_id) != str(seen):
        raise ReviewError(
            "The writer changed this review since you opened the page. Read the new version, "
            "then decide."
        )
    revision = review.latest_revision
    if review.latest_revision_id == review.shown_revision_id or decision_of(revision):
        raise ReviewError("This version has already been decided.")
    reason = _one_line(reason, DECISION_REASON_MAX)
    if not approve and not reason:
        raise ReviewError("Say why it is declined: the writer is shown the reason.")
    outcome = ReviewDecision.Outcome.APPROVED if approve else ReviewDecision.Outcome.DECLINED
    ReviewDecision.objects.create(
        revision=revision, outcome=outcome, reason=reason if not approve else "", by=actor
    )
    if approve:
        review.shown_revision = revision
        review.state = State.APPROVED
        review.save(update_fields=["shown_revision", "state"])
    elif review.shown_revision_id is None:
        review.state = State.DECLINED
        review.save(update_fields=["state"])
    record_event(
        "vendor_review.decided",
        actor=actor,
        request=request,
        target=review,
        metadata={"review_id": review.pk, "version": revision.number, "outcome": outcome},
    )
    name = review.vendor.name
    if approve:
        notify_writer(
            review,
            f"Your review of {name} was approved",
            f"Good news: your review of {name} was approved. Owners can now read "
            "it.\n\nThere is nothing you need to do.",
        )
    else:
        notify_writer(
            review,
            f"Your review of {name} was declined",
            f"The board did not approve your review of {name}.\n\nTheir reason: {reason}\n\n"
            "You do not need to do anything. If you like, you can edit the review on My "
            "reviews and send it again.",
        )
    return review


@transaction.atomic
@internal("vendor reviews: service")
def report(*, actor, review: VendorReview, reason: str, request=None) -> ReviewReport:
    """A resident reports an approved review. It stays visible until the board
    decides to hide it."""
    policy.require(actor, "vendor_review.report")
    review = VendorReview.objects.unscoped("report").select_for_update().get(pk=review.pk)
    if review.state != State.APPROVED:
        raise ReviewError("Only a review that is showing can be reported.")
    if review.author_id == actor.pk:
        raise ReviewError("This is your own review: you can withdraw it instead.")
    reason = _one_line(reason, REPORT_REASON_MAX)
    if not reason:
        raise ReviewError("Say what is wrong with the review.")
    if ReviewReport.objects.unscoped("duplicate report").filter(review=review, by=actor).exists():
        raise ReviewError("You have already reported this review.")
    rep = ReviewReport.objects.create(review=review, by=actor, reason=reason)
    record_event(
        "vendor_review.reported",
        actor=actor,
        request=request,
        target=review,
        metadata={"review_id": review.pk},
    )
    return rep


OLD_PAGE = "This page is out of date: read it again, then decide."


@internal("vendor reviews: service")
def decide_reports(
    *, actor, review: VendorReview, hide: bool, reason: str = "", request=None, seen=None
):
    """The board keeps a reported review visible, or hides it (with a reason).
    ``seen``: the ids of the reports on the moderator's page; one made since is
    read first, never closed unread."""
    policy.require(actor, "vendor_review.moderate")
    conflicts.refuse(actor, review, area="vendor_review", action="reports", request=request)
    with transaction.atomic():
        return _decide_reports(actor, review, hide, reason, request, seen)


def _decide_reports(actor, review, hide, reason, request, seen=None):
    review = VendorReview.objects.unscoped("moderate reports").select_for_update().get(pk=review.pk)
    open_ = list(reports_for(review, actor))
    if not open_:
        raise ReviewError("No one has an open report on this review.")
    if seen is not None and not {str(rep.pk) for rep in open_} <= set(seen):
        raise ReviewError(
            "Someone reported this review since you opened the page. Read the new report, then "
            "decide."
        )
    reason = _one_line(reason, DECISION_REASON_MAX)
    if hide and not reason:
        raise ReviewError("Say why it is hidden: the writer is shown the reason.")
    outcome = ReportDecision.Outcome.HIDDEN if hide else ReportDecision.Outcome.KEPT
    for rep in open_:
        ReportDecision.objects.create(report=rep, outcome=outcome, reason=reason, by=actor)
    if hide:
        review.state = State.HIDDEN
        review.save(update_fields=["state"])
        notify_writer(
            review,
            f"Your review of {review.vendor.name} was hidden",
            f"Your review of {review.vendor.name} was hidden after someone reported it.\n\n"
            f"The board's reason: {reason}\n\nThere is nothing you need to do.",
        )
    record_event(
        "vendor_review.report_decided",
        actor=actor,
        request=request,
        target=review,
        metadata={"review_id": review.pk, "outcome": outcome, "count": len(open_)},
    )


def hidden_reason(review: VendorReview) -> str:
    row = (
        ReportDecision.objects.unscoped("hidden reason for the writer")
        .filter(report__review=review, outcome=ReportDecision.Outcome.HIDDEN)
        .order_by("-at")
        .first()
    )
    return row.reason if row else ""


# --- The board's vendor curation ---


@transaction.atomic
@internal("vendor reviews: service")
def edit_vendor(
    *,
    actor,
    vendor: CommunityVendor,
    name,
    trade,
    phone="",
    website="",
    service_area="",
    association_vendor=None,
    request=None,
) -> CommunityVendor:
    policy.require(actor, "vendor_review.manage")
    vendor = CommunityVendor.objects.unscoped("edit vendor").select_for_update().get(pk=vendor.pk)
    name = _one_line(name, 120)
    if not name:
        raise ReviewError("Enter the business's name.")
    if not isinstance(trade, VendorTrade):
        raise ReviewError("Choose a trade from the list.")
    new = {
        "name": name,
        "trade": trade,
        "phone": _one_line(phone, 40),
        "website": clean_website(website),
        "service_area": _one_line(service_area, 120),
    }
    changed = [k for k, v in new.items() if getattr(vendor, k) != v]
    for k, v in new.items():
        setattr(vendor, k, v)
    link_changed = vendor.association_vendor_id != getattr(association_vendor, "pk", None)
    vendor.association_vendor = association_vendor
    vendor.save()
    if changed:
        record_event(
            "vendor_review.vendor_edited",
            actor=actor,
            request=request,
            target=vendor,
            metadata={"vendor_id": vendor.pk, "fields": ",".join(changed)},
        )
    if link_changed:
        record_event(
            "vendor_review.vendor_linked",
            actor=actor,
            request=request,
            target=vendor,
            metadata={
                "vendor_id": vendor.pk,
                "association_vendor_id": getattr(association_vendor, "pk", None),
            },
        )
    return vendor


@transaction.atomic
@internal("vendor reviews: service")
def save_trade(*, actor, trade: VendorTrade | None, name: str, active: bool, request=None):
    policy.require(actor, "vendor_review.manage")
    name = _one_line(name, 60)
    if not name:
        raise ReviewError("Enter a name for the trade.")
    clash = VendorTrade.objects.filter(name__iexact=name)
    if trade is not None:
        clash = clash.exclude(pk=trade.pk)
    if clash.exists():
        raise ReviewError("There is already a trade with that name.")
    if trade is None:
        last = VendorTrade.objects.order_by("-sort").first()
        trade = VendorTrade(sort=(last.sort + 10) if last else 10)
    elif not active and trade.active and VendorTrade.objects.filter(active=True).count() <= 1:
        raise ReviewError("Keep at least one trade in use.")
    trade.name, trade.active = name, bool(active)
    trade.save()
    record_event(
        "vendor_review.trade_saved",
        actor=actor,
        request=request,
        metadata={"trade_id": trade.pk, "active": trade.active},
    )
    return trade


# --- Merging duplicates ---


def _root_id(vendor_id: int, parents: dict[int, int | None]) -> int:
    seen = set()
    while parents.get(vendor_id) and vendor_id not in seen:
        seen.add(vendor_id)
        vendor_id = parents[vendor_id]
    return vendor_id


def _parents() -> dict[int, int | None]:
    return dict(
        CommunityVendor.objects.unscoped("merge chains").values_list("pk", "merged_into_id")
    )


@transaction.atomic
@internal("vendor reviews: service")
def merge(*, actor, survivor: CommunityVendor, entries, reason: str, request=None) -> VendorMerge:
    """One board member merges duplicate entries into the survivor: their
    reviews move, their names become aliases, one append-only record is kept.
    It can be undone entry by entry (``unmerge``)."""
    policy.require(actor, "vendor_review.merge")
    survivor = CommunityVendor.objects.unscoped("merge").select_for_update().get(pk=survivor.pk)
    if survivor.merged_into_id:
        raise ReviewError("The surviving entry has itself been merged into another.")
    ids = sorted({e.pk for e in entries} - {survivor.pk})
    if not ids:
        raise ReviewError("Choose at least one other entry to merge into the survivor.")
    reason = _one_line(reason, DECISION_REASON_MAX)
    if not reason:
        raise ReviewError("Say why they are the same business.")
    members = list(CommunityVendor.objects.unscoped("merge").select_for_update().filter(pk__in=ids))
    if len(members) != len(ids) or any(m.merged_into_id for m in members):
        raise ReviewError("Each entry to merge must be a separate, unmerged entry.")
    moved = (
        VendorReview.objects.unscoped("merge").filter(vendor__in=members).update(vendor=survivor)
    )
    row = VendorMerge.objects.create(
        kind=VendorMerge.Kind.MERGE,
        survivor=survivor,
        reason=reason,
        by=actor,
        reviews_moved=moved,
    )
    for m in members:
        VendorMergeMember.objects.create(merge=row, vendor=m, name=m.name)
        if survivor.association_vendor_id is None and m.association_vendor_id:
            survivor.association_vendor_id = m.association_vendor_id
            survivor.save(update_fields=["association_vendor"])
        m.merged_into = survivor
        m.save(update_fields=["merged_into"])
    record_event(
        "vendor_review.merged",
        actor=actor,
        request=request,
        target=survivor,
        metadata={
            "merge_id": row.pk,
            "survivor_id": survivor.pk,
            "entries": len(members),
            "reviews_moved": moved,
        },
    )
    return row


@transaction.atomic
@internal("vendor reviews: service")
def unmerge(*, actor, vendor: CommunityVendor, reason: str, request=None) -> VendorMerge:
    """Split one merged entry back out. The reviews that were originally
    written against it (or against an entry merged into it) go back to it."""
    policy.require(actor, "vendor_review.merge")
    vendor = CommunityVendor.objects.unscoped("unmerge").select_for_update().get(pk=vendor.pk)
    if not vendor.merged_into_id:
        raise ReviewError("This entry is not merged into another.")
    reason = _one_line(reason, DECISION_REASON_MAX)
    if not reason:
        raise ReviewError("Say why they are different businesses.")
    parents = _parents()
    old_root = _root_id(vendor.pk, parents)
    parent = vendor.merged_into
    parents[vendor.pk] = None
    moved = 0
    for review in (
        VendorReview.objects.unscoped("unmerge").filter(vendor_id=old_root).select_for_update()
    ):
        if _root_id(review.original_vendor_id, parents) == vendor.pk:
            review.vendor_id = vendor.pk
            review.save(update_fields=["vendor"])
            moved += 1
    last = (
        VendorMergeMember.objects.filter(vendor=vendor, merge__kind=VendorMerge.Kind.MERGE)
        .order_by("-merge__at", "-id")
        .select_related("merge")
        .first()
    )
    row = VendorMerge.objects.create(
        kind=VendorMerge.Kind.UNMERGE,
        survivor=parent,
        reverses=last.merge if last else None,
        reason=reason,
        by=actor,
        reviews_moved=moved,
    )
    VendorMergeMember.objects.create(merge=row, vendor=vendor, name=vendor.name)
    vendor.merged_into = None
    vendor.save(update_fields=["merged_into"])
    record_event(
        "vendor_review.unmerged",
        actor=actor,
        request=request,
        target=vendor,
        metadata={
            "merge_id": row.pk,
            "survivor_id": parent.pk,
            "vendor_id": vendor.pk,
            "reviews_moved": moved,
        },
    )
    return row


def mergeable_vendors(user):
    """Unmerged entries with their review counts (board and manager pages)."""
    if not policy.can(user, "vendor_review.queue"):
        return CommunityVendor.objects.for_user(user).none()
    return (
        CommunityVendor.objects.for_user(user)
        .filter(merged_into__isnull=True)
        .select_related("trade")
        .annotate(
            total_reviews=Count("reviews", distinct=True),
            shown_reviews=Count("reviews", filter=Q(reviews__state=State.APPROVED), distinct=True),
        )
        .order_by("name", "id")
    )


def merge_history(user):
    if not policy.can(user, "vendor_review.queue"):
        return VendorMerge.objects.none()
    return VendorMerge.objects.select_related("survivor", "by__person").prefetch_related("members")[
        :30
    ]


def merged_entries(vendor: CommunityVendor, user):
    """The entries merged into this vendor, as this person reads them."""
    return list(CommunityVendor.objects.for_user(user).filter(merged_into=vendor).order_by("name"))
