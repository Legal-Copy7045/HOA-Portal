"""Scoped data access: the reusable pattern for every lot- or person-owned model.

CLAUDE.md: "Every model that belongs to a lot or person must be reachable only
through a scoped manager/queryset ... The default manager must not return
unscoped data."

How to use it in any app:

    class Thing(ScopedModel):
        lot = models.ForeignKey("community.Lot", ...)
        scope_lot_path = "lot"            # or e.g. "request__lot"
        # or: scope_person_path = "person"

    Thing.objects.for_user(request.user)    # what views use
    Thing.objects.unscoped("reason")        # services, explicit and greppable
    with system_access("reason"): ...       # internal code paths in bulk

Any query on ``Thing.objects`` that was not scoped one of those ways raises
``UnscopedQueryError`` when it hits the database - including reverse
relations such as ``lot.things``. Forgetting to scope fails loudly in tests
instead of leaking data.

Who sees what is decided by core.policy:

* ``lot.view_all`` holders (board, auditor) see every row;
* owners see rows for lots they own *today*, or rows about themselves;
* everyone else sees nothing.
"""

from __future__ import annotations

import contextlib
from contextvars import ContextVar

from django.db import models

_system_reason: ContextVar[str | None] = ContextVar("hoa_system_access", default=None)


class UnscopedQueryError(RuntimeError):
    """A scoped model was queried without for_user(), unscoped() or system_access()."""


def internal(reason: str):
    """Decorator form of system_access for trusted service functions."""

    def decorator(fn):
        import functools

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            with system_access(reason):
                return fn(*args, **kwargs)

        return wrapper

    return decorator


@contextlib.contextmanager
def system_access(reason: str):
    """Allow unscoped queries inside this block (internal code only)."""
    if not reason:
        raise ValueError("system_access needs a reason")
    token = _system_reason.set(reason)
    try:
        yield
    finally:
        _system_reason.reset(token)


class ScopedQuerySet(models.QuerySet):
    _scope_ok = False

    def _clone(self):
        clone = super()._clone()
        clone._scope_ok = self._scope_ok
        return clone

    def _check(self) -> None:
        if not self._scope_ok and _system_reason.get() is None:
            raise UnscopedQueryError(
                f"{self.model.__name__} queried without scoping; use "
                f".for_user(user), .unscoped(reason) or system_access(reason)"
            )

    # --- scoping -------------------------------------------------------------
    def unscoped(self, reason: str) -> ScopedQuerySet:
        if not reason:
            raise ValueError("unscoped() needs a reason")
        clone = self._clone()
        clone._scope_ok = True
        return clone

    def for_user(self, user) -> ScopedQuerySet:
        from core import policy

        clone = self._clone()
        clone._scope_ok = True
        roles = policy.roles_for(user)
        if roles is policy.NO_ROLES or not roles.groups:
            return clone.none()
        if policy.can(user, "lot.view_all"):
            # A model may narrow the board side for one viewer (D184
            # follow-up: a household's private requests, when the board
            # chose so); most models have no such hook.
            narrow = getattr(self.model, "scope_for_staff", None)
            return narrow(clone, roles, user) if narrow is not None else clone
        return self.model.scope_for_owner(clone, roles)

    # --- every path that reaches the database --------------------------------
    def _fetch_all(self):
        if self._result_cache is None:
            self._check()
        super()._fetch_all()

    def count(self):
        self._check()
        return super().count()

    def exists(self):
        self._check()
        return super().exists()

    def contains(self, obj):
        self._check()
        return super().contains(obj)

    def aggregate(self, *args, **kwargs):
        self._check()
        return super().aggregate(*args, **kwargs)

    def iterator(self, *args, **kwargs):
        self._check()
        return super().iterator(*args, **kwargs)

    def in_bulk(self, *args, **kwargs):
        self._check()
        return super().in_bulk(*args, **kwargs)

    def update(self, **kwargs):
        self._check()
        return super().update(**kwargs)

    def delete(self):
        self._check()
        return super().delete()

    def explain(self, *args, **kwargs):
        self._check()
        return super().explain(*args, **kwargs)


class ScopedModel(models.Model):
    """Base for models that belong to a lot or a person."""

    scope_lot_path: str | None = None
    scope_person_path: str | None = None

    class Meta:
        abstract = True

    @classmethod
    def scope_for_owner(cls, queryset: ScopedQuerySet, roles) -> ScopedQuerySet:
        """Rows an owner (no lot.view_all) may see. Override to narrow further."""
        condition = models.Q(pk__in=[])
        if cls.scope_lot_path is not None:
            key = f"{cls.scope_lot_path}__in" if cls.scope_lot_path else "pk__in"
            condition |= models.Q(**{key: roles.account_lot_ids})
        if cls.scope_person_path is not None and roles.person_id is not None:
            key = cls.scope_person_path or "pk"
            condition |= models.Q(**{key: roles.person_id})
        return queryset.filter(condition)

    # Django's own validation queries the default manager; allow it.
    def validate_unique(self, exclude=None):
        with system_access("model validation"):
            return super().validate_unique(exclude)

    def validate_constraints(self, exclude=None):
        with system_access("model validation"):
            return super().validate_constraints(exclude)


def _since_q(field: str, since, at, late: bool = True) -> models.Q:
    """Made since a time on a home began on the day ``since``. ``at``: the
    moment the purchase was recorded, when a seller left that day: on the day
    itself (EXP-002, 0.109) or, recorded late, days after the deed's date.
    Until that moment the seller was the owner on record, and what was filed
    is theirs (D-SALE-RECORDED-LATE). ``late`` False: a late recording leaves
    the whole first day (the rule before, kept for notices: see
    ``owner_era_q``)."""
    from django.utils import timezone

    if at is not None and not late and timezone.localdate(at) > since:
        at = None
    if at is None:
        return models.Q(**{f"{field}__date__gte": since})
    return models.Q(**{f"{field}__date__gte": since, f"{field}__gte": at})


def _with_spans(roles, condition, *, lot_path: str, field: str, lots=None) -> models.Q:
    """``condition`` corrected for a home whose sale was moved or called off
    (``Lot.record_spans``, D-SALE-CHANGED-ERA): what was made while others were
    the owners on record is never this person's, and what was made while they
    were stays theirs, whatever the dates say now. ``lots``: only add for these."""

    def made(lot_id, first, until):
        return models.Q(**{f"{lot_path}_id": lot_id, f"{field}__gte": first, f"{field}__lt": until})

    for span in roles.barred_spans:
        condition &= ~made(*span)
    for span in roles.kept_spans:
        if lots is None or span[0] in lots:
            condition |= made(*span)
    return condition


def owner_era_q(
    roles, *, lot_path: str = "lot", created_field: str = "created_at", late: bool = True
) -> models.Q:
    """Rows about this person's account lots created since their access began,
    plus rows from a former ownership period (read-only history).

    A buyer must not read the seller's ARC requests, notices or resale
    paperwork; the seller keeps their own (security review 2026-11, A4;
    Milestone 3 former owners). A sale recorded late, days after the deed's
    date: the buyer's time begins when it was recorded, and what the seller
    filed until then stays the seller's (D-SALE-RECORDED-LATE).

    ``late`` False splits by the deed's day alone when the sale was recorded
    late, as before: for violation notices, which have rules of their own for
    a sale recorded late (``compliance.models.Violation.scope_for_owner``,
    ``community.services.former_period_at``).
    """
    condition = models.Q(pk__in=[])
    moments = {(lot, day): at for lot, day, at in roles.era_moments}
    for lot_id, since in roles.lot_since.items():
        lot = {f"{lot_path}_id": lot_id}
        condition |= models.Q(**lot) & _since_q(
            created_field, since, moments.get((lot_id, since)), late
        )
    condition |= former_era_q(roles, lot_path=lot_path, created_field=created_field, late=late)
    return _with_spans(roles, condition, lot_path=lot_path, field=created_field)


def former_era_q(
    roles, *, lot_path: str = "lot", created_field: str = "created_at", late: bool = True
) -> models.Q:
    """Rows from a former ownership period only, each end split at the moment
    the transfer was recorded: on the sale day or, recorded late, after it
    (``late`` False: then the whole sale day and no further, see
    ``owner_era_q``)."""
    import datetime

    from django.utils import timezone

    condition = models.Q(pk__in=[])
    ends = {period[:3]: period[3:] for period in roles.former_moments}
    for lot_id, start, end in roles.former_periods:
        lot = {f"{lot_path}_id": lot_id}
        began, at = ends.get((lot_id, start, end), (None, None))
        # The day they bought: only what came once that transfer was recorded.
        since_q = _since_q(created_field, start, began, late)
        condition |= models.Q(**lot, **{f"{created_field}__date__lt": end}) & since_q
        if at is not None:
            # The seller keeps what was made before the transfer was recorded:
            # that morning, or in the days until a late recording (bought that
            # same day: never the morning before their own purchase, 0.168.0
            # review EXP-003).
            until = {f"{created_field}__lt": at}
            if not late and timezone.localdate(at) > end:
                until = {f"{created_field}__date__lt": end + datetime.timedelta(days=1)}
            condition |= models.Q(**lot, **{f"{created_field}__date__gte": end}, **until) & since_q
    lots = {lot_id for lot_id, _start, _end in roles.former_periods}
    return _with_spans(roles, condition, lot_path=lot_path, field=created_field, lots=lots)


def owned_since_q(
    roles, lot_id: int, since, *, lot_path: str = "lot", field: str = "created_at"
) -> models.Q:
    """Rows about ``lot_id`` made since this person's ownership began on
    ``since``, splitting at the moment the transfer was recorded as
    ``owner_era_q`` does (EXP-002; Aikido #6 and #27): what was made before
    the transfer was recorded stays the seller's."""
    at = {(lot_, day): at for lot_, day, at in roles.era_moments}.get((lot_id, since))
    condition = models.Q(**{f"{lot_path}_id": lot_id}) & _since_q(field, since, at)
    return _with_spans(roles, condition, lot_path=lot_path, field=field, lots={lot_id})


def on_record_then(roles, lot_id: int, moment) -> bool | None:
    """On a home whose sale was changed later: whether this person (True) or somebody
    else (False) was the owner on record at ``moment``; None where the dates tell."""
    for spans, theirs in ((roles.kept_spans, True), (roles.barred_spans, False)):
        if any(lot == lot_id and first <= moment < until for lot, first, until in spans):
            return theirs
    return None


def owned_at(roles, lot_id: int, moment) -> bool:
    """Whether ``moment`` (an aware datetime) falls in this person's current
    ownership of ``lot_id``, the sale day split as in ``owned_since_q``."""
    from django.utils import timezone

    since = dict(roles.owned_since).get(lot_id)
    if since is None or moment is None:
        return False
    theirs = on_record_then(roles, lot_id, moment)
    if theirs is not None:
        return theirs
    if timezone.localdate(moment) < since:
        return False
    at = {(lot_, d): at for lot_, d, at in roles.era_moments}.get((lot_id, since))
    return at is None or moment >= at


def own_records(queryset, user):
    """Narrow an already scoped queryset to what this person sees as an owner,
    for the homeowner side of someone who is also on the board ("mine")."""
    from core import policy

    return queryset.model.scope_for_owner(queryset, policy.roles_for(user))


def wants_mine(request) -> bool:
    return request.GET.get("mine") == "1"
