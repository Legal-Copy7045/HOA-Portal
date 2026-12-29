"""Unified activity timeline per subject (D110): one history, newest first,
of a home, an ownership account, an ARC request, a notice (violation), an
owner request, a vendor, an invoice or an election.

Sources, merged when read:

* workflow steps (``core.WorkflowEvent``), as the subject's own page shows
  them (step, new state, who as the viewer may see it, the note);
* files attached to it (``documents.attachments.attachments_for``);
* thread messages, through ``comms.threads.messages_for`` (internal notes
  only for staff who may read them, never on their own matter);
* money: ledger entries of the account(s), payments of an invoice;
* for staff only: audit events about the subject and its parts, by the
  action's description (never metadata, network addresses or views and
  downloads), and for an election counts of ballots cast per day.

Who sees what (``for_subject``):

* the subject is fetched through its own scoped queryset (``for_user``), so
  out of scope is 404, exactly as on its own page;
* a viewer's own home, account and matters (D65) read as the homeowner's
  view even for a board member;
* owners and other residents get the homeowner's view only: no audit
  events, no internal messages, ledger entries of the accounts of their own
  time only (``owner era``), and only records scoped to them;
* vendors and invoices need ``finance.view``; an election's history
  ``election.history`` (board, manager, auditor): owners get 403;
* secret-ballot choices never appear: ballot, choice, participation and
  ballot-link records and any audit action about a ballot or choice are
  left out everywhere, and an election shows only how many ballots were
  cast each day, never which home.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from django.db.models import Q
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from core import policy
from core.scoping import system_access

KINDS = ("lot", "account", "arc", "violation", "request", "vendor", "invoice", "election")
LABELS = {
    "lot": "Home",
    "account": "Account",
    "arc": "Architectural request",
    "violation": "Notice",
    "request": "Owner request",
    "vendor": "Vendor",
    "invoice": "Invoice",
    "election": "Election",
}
SOURCES = {
    "activity": "Activity",
    "step": "Update",
    "file": "Document",
    "message": "Message",
    "money": "Payment or charge",
}
# Never on any timeline (secret ballots, D56/D68): the records and the
# actions about them.
SECRET_TARGETS = frozenset(
    {
        "governance.ballot",
        "governance.secretchoice",
        "governance.pendingsecretchoice",
        "governance.electionchoice",
        "governance.electionparticipation",
        "governance.ballotlink",
        "governance.surveyresponse",
        "governance.surveyanswer",
    }
)
SECRET_WORDS = ("ballot", "choice", "cast", "secret")
# Noise and access history (its own page, D72), not activity.
SKIPPED_SUFFIXES = (".viewed", ".downloaded", "_viewed", "_downloaded")
LIMIT = 400


@dataclass
class Entry:
    at: datetime.datetime
    source: str
    title: str
    detail: str = ""
    who: object = None  # a User, shown through {% actor_label %}
    who_label: str = ""  # shown as written instead (a thread's byline for this viewer)
    url: str = ""
    amount_cents: int | None = None
    note: str = ""

    @property
    def source_label(self) -> str:
        return SOURCES.get(self.source, self.source)


@dataclass
class Timeline:
    kind: str
    subject: object
    title: str
    staff: bool
    back_url: str
    entries: list[Entry] = field(default_factory=list)

    @property
    def label(self) -> str:
        return LABELS[self.kind]


def _aware(day: datetime.date) -> datetime.datetime:
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time(12)))


def _scoped_get(model, user, pk):
    obj = model.objects.for_user(user).filter(pk=pk).first()
    if obj is None:
        raise Http404
    return obj


def _staff(user, permission: str, obj) -> bool:
    """Staff view: the permission, and not the viewer's own matter (D65)."""
    from core import conflicts

    return policy.can(user, permission) and not conflicts.own_matter(user, obj)


# --- Sources ------------------------------------------------------------------------------


def _steps(workflow: str, obj, rows=None) -> list[Entry]:
    """``rows``: only these events, when the reader may not see them all."""
    from core.models import WorkflowEvent
    from core.templatetags.portal import state_label, step_label

    if rows is None:
        rows = WorkflowEvent.objects.filter(
            workflow=workflow, object_id=str(obj.pk)
        ).select_related("actor")
    return [
        Entry(
            e.created_at,
            "step",
            step_label(e),
            "" if step_label(e) == state_label(e.to_state) else f"Now {state_label(e.to_state)}",
            who=e.actor,
            note=e.note,
        )
        for e in rows
    ]


def _files(obj, url_name: str = "", readable=None) -> list[Entry]:
    """``readable``: picks the files this reader may see, when not all."""
    from documents.attachments import attachments_for

    out = []
    with system_access("timeline: files of a subject already in scope"):
        files = attachments_for(obj)
        for f in files if readable is None else readable(files):
            out.append(
                Entry(
                    f.uploaded_at,
                    "file",
                    f"File added: {f.original_filename}",
                    f.label,
                    who=f.uploaded_by,
                    url=reverse(url_name, args=[obj.pk, f.pk]) if url_name else "",
                )
            )
    return out


def _messages(kind: str, obj, user) -> list[Entry]:
    from comms import threads

    # Each line is labeled as the thread labels it for this viewer
    # (CodeRabbit sweep): Anonymous mode's "Another Homeowner" stays so on
    # the timeline, even for a board member reading their own matter.
    acc = threads.access(kind, obj, user)
    out = []
    for m in threads.messages_for(kind, obj, user):
        label = threads.byline(m, user, acc).get("who") or ""
        out.append(
            Entry(
                m.created_at,
                "message",
                "Internal note"
                if m.internal
                else ("Message from outside" if m.outside_code_id else "Message"),
                "",
                who=None if label else m.author,
                who_label=label,
                note=m.body,
            )
        )
    return out


def _audit(targets: list[tuple[str, str]]) -> list[Entry]:
    """Staff only: audit events about these (label, id) targets, by the
    action's description; never metadata, addresses, views or anything
    about a ballot or choice."""
    from django.db.models import Q

    from audit.actions import ACTIONS
    from audit.models import AuditEvent

    if not targets:
        return []
    condition = Q(pk__in=[])
    by_type: dict[str, list[str]] = {}
    for label, pk in targets:
        by_type.setdefault(label, []).append(str(pk))
    for label, ids in by_type.items():
        if label in SECRET_TARGETS:
            continue
        condition |= Q(target_type=label, target_id__in=ids)
    out = []
    for e in AuditEvent.objects.filter(condition).select_related("actor")[:LIMIT]:
        action = e.action
        if action.endswith(SKIPPED_SUFFIXES) or any(w in action for w in SECRET_WORDS):
            continue
        spec = ACTIONS.get(action)
        title = spec.description if spec else action.replace(".", ": ").replace("_", " ")
        detail = "" if e.outcome == "success" else f"Outcome: {e.get_outcome_display()}"
        out.append(Entry(e.occurred_at, "activity", title, detail, who=e.actor))
    return out


def _ledger(entries) -> list[Entry]:
    return [
        Entry(
            _aware(e.posted_on),
            "money",
            e.get_kind_display(),
            e.description,
            who=e.posted_by,
            amount_cents=e.amount_cents,
        )
        for e in entries
    ]


def _owner_since(user, lot_id: int) -> datetime.date | None:
    roles = policy.roles_for(user)
    since = roles.lot_since.get(lot_id)
    if since is not None:
        return since
    starts = [start for lid, start, _end in roles.former_periods if lid == lot_id]
    return min(starts) if starts else None


def _own_accounts(user, lot_id: int) -> set[int]:
    """The ownership accounts of ``lot_id`` the viewer's own time covers: the one
    open today while they own the home or are its contact, and their former ones."""
    from community.models import Account
    from ledger.accounts import current_account_id

    roles = policy.roles_for(user)
    own: set[int] = set()
    if lot_id in roles.account_lot_ids:
        current = current_account_id(lot_id)
        if current is not None:
            own.add(current)
    if roles.former_account_ids:
        own |= set(
            Account.objects.unscoped("own former accounts")
            .filter(lot_id=lot_id, pk__in=roles.former_account_ids)
            .values_list("pk", flat=True)
        )
    return own


# --- Subjects -----------------------------------------------------------------------------


def _lot(pk: int, user) -> Timeline:
    from arc.models import ArcRequest
    from community.models import Account, Lot, Ownership
    from compliance.models import Violation
    from ledger.models import LedgerEntry
    from operations.models import OwnerRequest

    lot = _scoped_get(Lot, user, pk)
    staff = _staff(user, "lot.view_all", lot)
    arcs = list(ArcRequest.objects.for_user(user).filter(lot=lot))
    violations = list(Violation.objects.for_user(user).filter(lot=lot))
    requests = list(OwnerRequest.objects.for_user(user).filter(lot=lot))
    if not staff:
        from compliance.services import rows_as_read

        violations = rows_as_read(user, [v for v in violations if v.noticed_at is not None])
    out: list[Entry] = []
    for a in arcs:
        out.append(_summary(a.created_at, "Architectural request", a, "arc_detail", user))
    for v in violations:
        out.append(_summary(v.noticed_at or v.created_at, "Notice", v, "violation_detail", user))
    for r in requests:
        out.append(_summary(r.created_at, "Owner request", r, "request_detail", user))
    entries = LedgerEntry.objects.for_user(user).filter(lot=lot)
    if staff:
        accounts = list(Account.objects.for_user(user).filter(lot=lot))
        ownerships = list(Ownership.objects.for_user(user).filter(lot=lot))
        targets = [("community.lot", lot.pk)]
        targets += [("community.account", a.pk) for a in accounts]
        targets += [("community.ownership", o.pk) for o in ownerships]
        out += _audit(targets)
    else:
        since = _owner_since(user, lot.pk)
        entries = entries.none() if since is None else entries.filter(posted_on__gte=since)
        # Only the accounts of the viewer's own time (CodeRabbit sweep, ledger-money-2
        # F013): an entry staff post after a sale to the seller's account, or the buyer's
        # entries for a seller looking back, carries a date in the other owner's view, so
        # the date alone never decides.
        entries = entries.filter(account_id__in=_own_accounts(user, lot.pk))
    out += _ledger(entries.select_related("posted_by"))
    back = reverse("lot_detail", args=[lot.pk]) if staff else reverse("my_lot")
    return Timeline("lot", lot, lot.label, staff, back, out)


def _name(obj) -> str:
    title = getattr(obj, "title", "") or getattr(obj, "subject", "")
    if not title and hasattr(obj, "get_category_display"):
        title = obj.get_category_display()
    return str(title or f"#{obj.pk}")


def _summary(at, noun: str, obj, url_name: str, user) -> Entry:
    from core.templatetags.portal import state_label

    title = _name(obj)
    return Entry(
        at,
        "activity",
        f"{noun}: {title}",
        f"Now {state_label(getattr(obj, 'state', ''))}",
        url=reverse(url_name, args=[obj.pk]),
    )


def _account(pk: int, user) -> Timeline:
    from community.models import Account
    from ledger.models import LedgerEntry

    account = _scoped_get(Account, user, pk)
    staff = _staff(user, "lot.view_all", account)
    if not staff:
        roles = policy.roles_for(user)
        own_now = account.lot_id in roles.account_lot_ids and account.is_active
        if not (own_now or account.pk in roles.former_account_ids):
            raise Http404  # another owner's period of a home (a buyer, a seller)
    # The page of an account was checked above; a former owner's own account is not in the
    # list of entries a present owner reads.
    entries = LedgerEntry.objects.unscoped("timeline of an account the person may open").filter(
        account=account
    )
    if not staff and not own_now:
        entries = entries.filter(_own_time(user, account))
    out = _ledger(entries.select_related("posted_by"))
    if staff:
        out += _audit([("community.account", account.pk)])
    back = reverse("lot_detail", args=[account.lot_id]) if staff else reverse("my_account")
    return Timeline("account", account, f"Account {account.number}", staff, back, out)


def _own_time(user, account) -> Q:
    """The entries of an account from a former owner's own time on it. Somebody who left the
    deed while the others stayed reads nothing posted since; when the account ended with
    them, what was recorded on it later (a last payment) is still theirs."""
    from ledger.yearly_summary import _owner_windows

    mine = Q(pk__in=[])
    for theirs, start, last in _owner_windows(user, account.lot):
        if theirs.pk != account.pk or (last is not None and last < start):
            continue  # another account, or an ownership taken back the day it began
        window = Q(posted_on__gte=start)
        ended = account.closed_on
        if last is not None and (ended is None or last + datetime.timedelta(days=1) < ended):
            window &= Q(posted_on__lte=last)
        mine |= window
    return mine


def _matter(kind: str, pk: int, user) -> Timeline:
    from comms import threads

    model = threads._model(kind)
    obj = _scoped_get(model, user, pk)
    view_perm, _post = threads.STAFF[kind]
    staff = _staff(user, view_perm, obj)
    if kind == "violation" and not staff and obj.noticed_at is None:
        raise Http404  # not yet sent to the owner
    file_url = {"arc": "arc_file", "violation": "violation_file", "request": "request_file"}[kind]
    detail_url = threads.DETAIL_URLS[kind]
    rows = readable = None
    if kind == "violation":
        # Each owner reads the steps and files of their own time (#706).
        from compliance import services as compliance

        rows = compliance.history_for(user, obj)

        def readable(files):
            return compliance.readable_files(user, obj, files)

    out = _steps({"arc": "arc", "violation": "violation", "request": "request"}[kind], obj, rows)
    out += _files(obj, file_url, readable)
    out += _messages(kind, obj, user)
    if staff:
        out += _audit([(obj._meta.label_lower, obj.pk)])
    if kind == "violation":
        # A former owner reads the notice as it stood when they left (#706).
        from compliance.services import in_readers_time

        out = [e for e in out if in_readers_time(user, obj, e.at)]
    return Timeline(kind, obj, _name(obj), staff, reverse(detail_url, args=[obj.pk]), out)


def _finance(user):
    if not policy.can(user, "finance.view"):
        from django.core.exceptions import PermissionDenied

        raise PermissionDenied


def _invoice(pk: int, user) -> Timeline:
    from operations.models import Invoice

    _finance(user)
    inv = Invoice.objects.select_related("vendor").filter(pk=pk).first()
    if inv is None:
        raise Http404
    out = _steps("invoice", inv) + _files(inv, "invoice_file")
    for p in inv.payments.select_related("recorded_by"):
        out.append(
            Entry(
                _aware(p.paid_on),
                "money",
                ("Rest closed, not paid" if p.amount_cents > 0 else "Rest owed again")
                if p.method == "less"
                else "Payment recorded"
                if p.amount_cents > 0
                else "Payment reversed",
                p.get_method_display(),
                who=p.recorded_by,
                amount_cents=p.amount_cents,
            )
        )
    out += _audit([("operations.invoice", inv.pk)])
    title = f"Invoice {inv.number or inv.pk} · {inv.vendor.name}"
    return Timeline("invoice", inv, title, True, reverse("invoice_detail", args=[inv.pk]), out)


def _vendor(pk: int, user) -> Timeline:
    from core.templatetags.portal import state_label
    from operations.models import Contract, Invoice, Vendor

    _finance(user)
    vendor = Vendor.objects.filter(pk=pk).first()
    if vendor is None:
        raise Http404
    out: list[Entry] = []
    invoices = list(Invoice.objects.filter(vendor=vendor))
    for inv in invoices:
        out.append(
            Entry(
                inv.created_at,
                "activity",
                f"Invoice {inv.number or inv.pk} entered",
                f"Now {state_label(inv.state)}",
                amount_cents=inv.amount_cents,
                url=reverse("timeline_invoice", args=[inv.pk]),
            )
        )
    contracts = list(Contract.objects.filter(vendor=vendor))
    for c in contracts:
        out.append(
            Entry(
                c.created_at,
                "activity",
                f"Contract: {c.title}",
                f"Now {state_label(c.state)}",
                url=reverse("contract_detail", args=[c.pk]),
            )
        )
    targets = [("operations.vendor", vendor.pk)]
    targets += [("operations.contract", c.pk) for c in contracts]
    out += _audit(targets)
    return Timeline(
        "vendor", vendor, vendor.name, True, reverse("vendor_detail", args=[vendor.pk]), out
    )


def _election(pk: int, user) -> Timeline:
    from django.db.models import Count
    from django.db.models.functions import TruncDate

    from governance.models import Election, ElectionParticipation, ElectionResult

    policy.require(user, "election.history")
    election = Election.objects.filter(pk=pk).first()
    if election is None:
        raise Http404
    out = _audit([("governance.election", election.pk)])
    # How many ballots were cast each day: never which home or how.
    with system_access("timeline: ballots cast per day, counts only"):
        days = (
            ElectionParticipation.objects.unscoped("election: election turnout")
            .filter(election=election)
            .annotate(day=TruncDate("cast_at"))
            .values("day")
            .annotate(n=Count("id"))
            .order_by("day")
        )
        for row in days:
            out.append(
                Entry(
                    _aware(row["day"]),
                    "activity",
                    f"{row['n']} ballot{'s' if row['n'] != 1 else ''} received",
                    "Counts only: never which home or how it voted",
                )
            )
        for r in ElectionResult.objects.filter(election=election):
            out.append(Entry(r.recorded_at, "activity", "Result recorded", ""))
    return Timeline(
        "election",
        election,
        election.title,
        True,
        reverse("election_detail", args=[election.pk]),
        out,
    )


BUILDERS = {
    "lot": _lot,
    "account": _account,
    "vendor": _vendor,
    "invoice": _invoice,
    "election": _election,
}


def for_subject(kind: str, pk: int, user) -> Timeline:
    if kind not in KINDS:
        raise Http404
    if not getattr(user, "is_authenticated", False):
        raise Http404
    if kind in ("arc", "violation", "request"):
        timeline = _matter(kind, pk, user)
    else:
        timeline = BUILDERS[kind](pk, user)
    timeline.entries.sort(key=lambda e: e.at, reverse=True)
    timeline.entries = timeline.entries[:LIMIT]
    return timeline
