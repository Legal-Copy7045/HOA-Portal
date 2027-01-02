"""My items: one queue of everything waiting on the signed-in person, with a
count per area for the top of the My items page. Each item links to the page where the
real workflow step is taken (approve, decide, reply...), not just a comment.

Items come from each area's own scoped queries, so nobody sees an item for
something they could not open.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.db.models import F, Max
from django.urls import reverse
from django.utils import timezone

from core import policy
from core.dates import short_date
from core.scoping import own_records, system_access

# Item.kind of an open vote, election or survey waiting for this person's
# ballot or answer: the owner's dashboard groups them into one row (D-MENUS).
BALLOT = "ballot"


# The states where a staff follow-up date no longer means anything (the
# matter is finished): not in My items, and not on the page (WD-BOARD-033).
FOLLOW_UP_ENDED = {
    "violation": ("cured", "dismissed", "closed"),
    "collection": ("closed",),
    "work_order": ("completed", "closed", "cancelled"),
}


@dataclass
class Item:
    area: str
    title: str
    detail: str
    url: str
    tone: str = "info"  # info, warning, danger
    due: datetime.date | None = None
    # The sidebar entry that shows this item in its count bubble (a URL name,
    # with "?mine=1" for the homeowner side). Defaults from the area.
    nav: str = ""
    # Icon in lists; defaults from the area (UX review: one icon per area).
    icon: str = ""
    # An optional shortcut shown beside the item (e.g. "Pay $150.00").
    action_label: str = ""
    action_url: str = ""
    # Whose work it is (D64): "home" for the person's own home and login
    # (their account, requests, ballots, sign-in), "board" for work done for
    # the association. Defaults from the area; the dashboard of someone with
    # both shows them under "Your home" and "Board work".
    side: str = ""
    # An approval that "Decisions waiting for you" can record with the
    # others under one confirmation (core/batch_decisions.py): (kind, id).
    decision: tuple = ()
    # What the item's words show of it (``batch_decisions.Kind.version``), read with them.
    seen: str = ""
    # "owe": a balance due on the person's own account (the dashboard's
    # "What you owe" card, D133).
    kind: str = ""
    # WP-014 (0.54.0): for "owe", My account's Make a payment panel for that
    # home ("" when this person cannot pay it online).
    pay_url: str = ""
    # 0.60.0: a reminder the person may turn off for their own login (a key
    # of accounts.reminders.KEYS; "" for everything else and for board/staff).
    dismiss_key: str = ""
    # For "owe": the home's lot id, so the dashboard's balance card finds its
    # own home's item exactly (review BUG-003: never by address text).
    lot_id: int | None = None
    # For "owe" when it cannot be paid online here (0.67.0, WD-HOME-001): how
    # to pay instead, in one plain sentence ("Mail a check to ..."), and the
    # payment slips to send with it ("" when checks are not accepted).
    pay_note: str = ""
    slips_url: str = ""

    def __post_init__(self):
        if not self.nav:
            self.nav = AREA_NAV.get(self.area, "")
        if not self.icon:
            self.icon = AREA_ICONS.get(self.area, "clock")
        if not self.side:
            self.side = HOME if self.area in HOME_AREAS else BOARD_SIDE

    @property
    def overdue(self) -> bool:
        return bool(self.due and self.due < timezone.localdate())


HOME, BOARD_SIDE = "home", "board"
# "Review your text message settings" (community.checklist.texts_item): its Dismiss button posts
# the page's ``texts-dismiss`` form (partials/texts_dismiss_form.html).
TEXTS_KIND = "texts"
# Areas whose items carry a deadline set by law or the governing documents
# (records requests under the Act, statutory recurring deadlines, official
# notices that need a paper copy): a shortened list (the dashboard) never
# leaves them out (WT-023).
LEGAL_AREAS = frozenset(
    {"Records requests", "Resale certificates", "Recurring deadlines", "Paper mail"}
)


DECIDE_WITHIN_DAYS = 7


def decide_now(item: Item, today: datetime.date | None = None) -> bool:
    """A decision only this person's vote can settle, due within a week (or
    late): a written consent about to lapse goes ahead of a renewal that has
    been overdue for a year (issue 693)."""
    if not item.decision or not item.due:
        return False
    today = today or timezone.localdate()
    return item.due <= today + datetime.timedelta(days=DECIDE_WITHIN_DAYS)


def priority(item: Item) -> tuple:
    """Sort key for a shortened list: decisions due within a week, then
    overdue, then items with a legal deadline, then anything else with a due
    date, soonest first; the rest keep their order (sorted() is stable), the
    optional review of one's text settings last."""
    if item.kind == TEXTS_KIND:
        return (4, datetime.date.max)
    if decide_now(item):
        rank = -1
    elif item.overdue:
        rank = 0
    elif item.area in LEGAL_AREAS:
        rank = 1
    elif item.due:
        rank = 2
    else:
        rank = 3
    return (rank, item.due or datetime.date.max)


# Areas that are always the person's own (Voting items say per item: a
# ballot is the voter's own, the turnout of a closing vote is board work).
HOME_AREAS = frozenset({"My home", "Sign-in and security"})

# Who has a queue page (staff); owners see items waiting on them on Home.
MY_ITEMS_PERMISSIONS = (
    "request.manage",
    "compliance.manage",
    "account.approve_change",
    "invoice.approve",
    "arc.intake",
    "arc.decide",
    "task.manage",
)

AREA_NAV = {
    "Resolutions and policies": "resolutions",
    "Board agenda": "board_agenda",
    "Board letters": "board_letters",
    "Invoices": "invoices",
    # Decisions waiting for you (D134) is not in the sidebar: My items' total.
    "Second approvals": "approvals",
    "Homes and owners": "lot_list",
    "Common area bookings": "reservations",
    "Recurring deadlines": "tasks",
    "People": "people",
    "Invitations": "rollout",
    "Voting": "voting",
    # D179: owner questions count on the one Inbox entry.
    "Owner requests": "inbox",
    "Architectural review": "arc_list",
    "Violations": "violations",
    "Collections": "collections",
    "Work orders": "work_orders",
    # D-INSPECT: rounds due and findings waiting for a work order.
    "Inspections": "inspections",
    "Records requests": "records_requests",
    # 0.88.0: resale certificates count on the Finance overview's Resale
    # certificates card (its bubble sums the cards, D89).
    "Resale certificates": "resales",
    # 0.74.0: not in the menu chip (the Inbox chip counts waiting email only).
    "Inbox": "",
    "Tasks": "tasks",
    "Vendors": "vendors",
    "Renewals": "renewals",
    "Records retention": "records_retention",
    "Setup": "community_settings",
    "Paper mail": "paper_mail",
    "Signatures": "signatures",
    "Review moderation": "vendor_review_moderation",
    "Committees": "committees_manage",
    "Incidents": "sysadmin_activity",
    # Not in the sidebar: counted only in My items' own total.
    "Keys and connections": "",
    "Security": "security_level",
    "System administration": "",
    "Sign-in and security": "",
}

AREA_ICONS = {
    "Resolutions and policies": "pencil",
    "Board agenda": "list",
    "My home": "home",
    "Owner requests": "message",
    "Second approvals": "check-circle",
    "Invoices": "receipt",
    "Homes and owners": "map",
    "Common area bookings": "calendar",
    "People": "users",
    "Invitations": "send",
    "Voting": "vote",
    "Architectural review": "pencil",
    "Violations": "flag",
    "Collections": "dollar",
    "Finance overview": "receipt",
    "Work orders": "wrench",
    "Inspections": "clipboard",
    "Vendors": "shield",
    "Renewals": "shield",
    "Records retention": "clock",
    "Records requests": "inbox",
    "Resale certificates": "receipt",
    "Inbox": "message",
    "Recurring deadlines": "calendar",
    "Tasks": "list",
    "Setup": "sliders",
    "Paper mail": "paper-mail",
    "Signatures": "pencil",
    "Board letters": "email",
    "Review moderation": "flag",
    "Committees": "users",
    "Incidents": "alert",
    "Keys and connections": "key",
    "Security": "lock",
    "System administration": "key",
    "Sign-in and security": "key",
}

# Each group is named after the menu entry its items open (WT-006).
AREAS = [
    "My home",
    "Voting",
    "Owner requests",
    "Second approvals",
    "Board agenda",
    "Resolutions and policies",
    "Board letters",
    "Invoices",
    "Homes and owners",
    "Common area bookings",
    "Architectural review",
    "Violations",
    "Collections",
    "Finance overview",
    "Work orders",
    "Inspections",
    "Vendors",
    "Renewals",
    "Records requests",
    "Resale certificates",
    "Inbox",
    "Records retention",
    "Recurring deadlines",
    "Tasks",
    "People",
    "Paper mail",
    "Signatures",
    "Review moderation",
    "Committees",
    "Incidents",
    "Keys and connections",
    "Security",
    "System administration",
    "Setup",
    "Sign-in and security",
]


def decisions_url(kind: str = "") -> str:
    """Decisions waiting for you (D134), filtered to one kind or group."""
    url = reverse("decisions")
    return f"{url}?kind={kind}" if kind else url


def own_matter_title(label: str, matter) -> str:
    """'request #12', 'booking #3' ... for the own-matter coverage warning."""
    return f"{label} #{matter.pk}"


def _due_tone(due, today) -> str:
    if due is None:
        return "info"
    if due < today:
        return "danger"
    return "warning" if due <= today + datetime.timedelta(days=2) else "info"


def items_for(user) -> list[Item]:
    roles = policy.roles_for(user)
    g = roles.groups
    can = policy.can
    today = timezone.localdate()
    out: list[Item] = []
    from core import conflicts

    def own(obj) -> bool:
        # Own matters (D65): staff work on one's own home's matter is another
        # board member's, so it never waits on this person as staff.
        return conflicts.own_matter(user, obj)

    # Owner requests: assigned to me, or nobody's yet; overdue first.
    if can(user, "request.manage"):
        from django.db.models import Q

        from operations.models import OPEN_REQUEST_STATES, OwnerRequest

        # Every open question in scope is read once: the Inbox entry's count
        # (D200, "Needs reply") takes their number from here, so the menu
        # costs no extra query; My items keeps those assigned to me or nobody.
        every_open = list(
            OwnerRequest.objects.for_user(user)
            .filter(state__in=OPEN_REQUEST_STATES)
            .select_related("lot")
            .order_by("respond_by", "created_at")
        )
        user._open_question_count = len(every_open)
        open_requests = [
            r for r in every_open if r.assignee_id is None or r.assignee_id == roles.person_id
        ]
        from operations.services import asker_names

        names = asker_names(open_requests)  # "" in Anonymous mode (release review B6)
        for r in open_requests:
            if own(r):
                continue
            if r.first_response_at is None and r.respond_by:
                lead = "Response overdue since" if r.is_overdue else "Respond by"
                detail = f"{lead} {short_date(r.respond_by)}"
                tone = "danger" if r.is_overdue else _due_tone(r.respond_by, today)
            else:
                detail, tone = r.get_state_display(), "info"
            who = "unassigned" if r.assignee_id is None else "assigned to you"
            out.append(
                Item(
                    "Owner requests",
                    # Owner 2026-12-08: who asked, and the home.
                    f"#{r.pk} {r.subject} ({_asked(names.get(r.pk), r.lot.label)})",
                    f"{r.get_request_type_display()} · {who} · {detail}",
                    reverse("request_detail", args=[r.pk]),
                    tone,
                    r.respond_by if r.first_response_at is None else None,
                )
            )

    # Invoices I can approve (not approved by me yet).
    if can(user, "invoice.approve"):
        from django.db.models import Case, Q, When

        from operations.models import Invoice, InvoiceApproval
        from operations.services import is_vendor, may_approve_own, sent_by

        done = InvoiceApproval.objects.filter(approver=user).values_list("invoice_id", flat=True)
        # One page's budget and books, shared by every invoice (D-SPEED-NAV).
        from operations import spending

        pending = list(
            Invoice.objects.filter(state="pending_approval")
            .exclude(pk__in=done)
            .annotate(mine=Case(When(Q(entered_by=user) | sent_by(user), then=True), default=False))
            .select_related("vendor", "entered_by", "category")
        )
        budget_memo = spending.read_together(pending)
        for inv in pending:
            # Their own only up to the amount, or as the only board member (D-OWN-BILL).
            if inv.mine and not may_approve_own(user, inv):
                continue
            if is_vendor(user, inv.vendor):  # never theirs, at any amount
                continue
            # 0.55: an invoice without its file, or over budget, contract or
            # estimate, is approved from its page (with a note), not in a batch.
            check = spending.approval_view(inv, budget_memo)
            detail = (
                "Needs your approval"
                if check["has_file"] and not check["warnings"]
                else "Needs your approval: no invoice file yet"
                if not check["has_file"]
                else "Needs your approval: " + check["warnings"][0]
            )
            # WD-BOARD-008 (0.68.0): the facts to decide on, in the row: the
            # amount and who entered it (the due date is the item's own).
            from core.money import format_cents
            from core.people import display_name

            asked = display_name(inv.entered_by) if inv.entered_by_id else ""
            detail += f" · {format_cents(inv.amount_cents)} on {inv.category}" + (
                f" · entered by {asked}" if asked else ""
            )
            out.append(
                Item(
                    "Invoices",
                    # The vendor's own invoice number, not a portal record number (WT-005).
                    f"Invoice {inv.number} · {inv.vendor}",
                    detail,
                    reverse("invoice_detail", args=[inv.pk]),
                    "warning",
                    inv.due_date,
                    nav="invoices",
                    decision=("invoice", inv.pk)
                    if check["has_file"] and not check["warnings"]
                    else (),
                    seen=str(inv.category_id),
                )
            )
    if can(user, "seat.manage"):
        from community.models import BoardSeatNomination
        from community.services import seat_follows

        for n in (
            BoardSeatNomination.objects.for_user(user).filter(outcome="").exclude(nominated_by=user)
        ):
            if n.person.user_id != user.pk:
                out.append(
                    Item(
                        "Second approvals",
                        f"Proposed board seat: {n.person.display_name}",
                        "Needs a second board member" + seat_follows(n),
                        decisions_url("second"),
                        "warning",
                        nav="approvals",
                        decision=("seat_nomination", n.pk),
                    )
                )
    if can(user, "person.merge", second=True):
        # D-MERGE: a merge (or its undo) another board member proposed.
        from community import merges

        for p in merges.waiting_for(user):
            verb = "Merge" if p.action == "merge" else "Undo the merge of"
            out.append(
                Item(
                    "Second approvals",
                    f"{verb} {p.duplicate.display_name} into {p.keeper.display_name}",
                    "Needs a second board member",
                    reverse("person_merge_proposal", args=[p.pk]),
                    "warning",
                    nav="approvals",
                )
            )
    if can(user, "login.suspend_confirm", second=True) or can(
        user, "login.remove_approve", second=True
    ):
        # D-SUSPEND: an emergency suspension to confirm (it lifts by itself
        # otherwise) or a removal to approve, from another board member.
        from accounts import suspension

        for step, event, name in suspension.waiting_for(user):
            if step == "confirm":
                when = timezone.localtime(event.expires_at).strftime("%b %-d, %-I:%M %p")
                title = f"Confirm the emergency suspension of {name}'s login"
                detail = f"Needs a second board member; it lifts by itself {when}"
                due = timezone.localtime(event.expires_at).date()
            else:
                title = f"Remove {name}'s login for good"
                detail = "Needs a second board member"
                due = None
            out.append(
                Item(
                    "Second approvals",
                    title,
                    detail,
                    reverse("suspended_logins") + "#waiting",
                    "danger" if step == "confirm" else "warning",
                    due=due,
                    nav="approvals",
                )
            )
    from core import setup_mode

    # Stand-in SIR-1102: not while setting up (a Blank start seats the first board
    # member before the register import has linked anyone's home). Setup mode entered
    # again later is no such time (catch-up #416).
    if can(user, "seat.manage") and not setup_mode.first_setup():
        # Board members selling their home resign first (D66): an
        # owner-elected seat whose holder no longer owns a home here (every
        # new seat is owner-elected since 0.88.0; seats stored before as
        # declarant-appointed are history).
        from community.models import BoardSeat, Ownership, SeatType

        with system_access("seats without a home"):
            seats = list(
                BoardSeat.objects.active()
                .filter(seat_type=SeatType.OWNER_ELECTED)
                .select_related("person")
            )
            owning = set(
                Ownership.objects.active()
                .filter(person_id__in=[s.person_id for s in seats])
                .values_list("person_id", flat=True)
            )
        for seat in seats:
            if seat.person_id not in owning:
                out.append(
                    Item(
                        "People",
                        f"End {seat.person.display_name}'s board seat",
                        "They no longer own a home here; a board member selling their home "
                        "resigns from the board first",
                        reverse("person_detail", args=[seat.person_id]),
                        "warning",
                        nav="people",
                    )
                )
    if can(user, "role.sysadmin.approve"):
        from community.models import SysadminNomination

        for n in SysadminNomination.objects.for_user(user).select_related("person"):
            if n.is_open and n.nominated_by_id != user.pk and n.person.user_id != user.pk:
                out.append(
                    Item(
                        "Second approvals",
                        f"Sysadmin nomination: {n.person.display_name}",
                        "Needs a second board member",
                        decisions_url("second"),
                        "warning",
                        nav="approvals",
                        decision=("sysadmin_nomination", n.pk),
                    )
                )

    if can(user, "new_method.confirm"):
        # BUG-001: a passkey or app added from a phone-code session by someone
        # with a role lifts the elevation guard only once another board
        # member confirms it (never one's own).
        from accounts import new_methods

        waiting = len(new_methods.to_confirm(user))
        if waiting:
            out.append(
                Item(
                    "Second approvals",
                    f"{waiting} new sign-in method{'' if waiting == 1 else 's'} to confirm",
                    "Someone with a role added a passkey or app after a code by phone; check "
                    "with them directly, then confirm",
                    reverse("new_method_confirmations"),
                    "warning",
                    nav="approvals",
                )
            )
    if can(user, "mfa_reset.approve"):
        from accounts.mfa_reset import household_bars
        from accounts.models import MfaReset

        for reset in MfaReset.objects.for_user(user):
            if (
                reset.status == "awaiting_approval"
                and reset.started_by_id != user.pk
                and reset.subject_id != user.pk
                and not household_bars(user, reset.subject, page=True)
            ):
                out.append(
                    Item(
                        "Second approvals",
                        "Sign-in reset",
                        "Needs a second board member; approving it shows you a one-time code",
                        decisions_url("second"),
                        "warning",
                        nav="approvals",
                        decision=("mfa_reset", reset.pk),
                    )
                )
    if can(user, "invoice.record_payment"):
        from operations import use_charges
        from operations.models import Invoice

        to_pay = (
            Invoice.objects.filter(state="approved").exclude(use_charges.paid_by_charge()).count()
        )
        if to_pay:
            out.append(
                Item(
                    "Invoices",
                    f"{to_pay} approved invoice{'' if to_pay == 1 else 's'} to pay",
                    "Record the payment when the check is cut",
                    reverse("invoices") + "?state=approved",
                    "info",
                    nav="invoices",
                )
            )
    # 0.55: a contract's expected invoice missing, a contract near its total.
    from operations import service_topups, spending

    out.extend(spending.my_items(user, today))
    # A service's top-up rule to approve, and its bank lines to check.
    out.extend(service_topups.my_items(user))
    # Bank lines that may pay a bill (D-BILL-SETTLE), an automation to approve.
    from governance import meeting_prep
    from ledger import auto_budget
    from ledger.bankfeeds import settle
    from operations import standing

    out.extend(standing.my_items(user))
    out.extend(meeting_prep.my_items(user))  # what the next board meeting lacks
    out.extend(auto_budget.my_items(user))
    out.extend(settle.my_items(user))
    # A work order's estimate and a draft contract waiting for a board
    # member's approval (2026-12-12 sweep).
    waiting = spending.waiting_estimates() if can(user, "workorder.manage") else None
    out.extend(spending.approval_items(user, waiting))
    out.extend(spending.refused_quote_items(user, waiting))

    if can(user, "account.approve_change"):
        from community.models import AccountChangeRequest

        for ch in (
            AccountChangeRequest.objects.for_user(user)
            .filter(state="pending")
            .exclude(requested_by=user)
            .select_related("account__lot")
        ):
            if own(ch):
                continue
            out.append(
                Item(
                    "Homes and owners",
                    f"{ch.account.lot.label}: {ch.get_action_display().lower()} on the account",
                    "An owner asked for this change",
                    reverse("lot_detail", args=[ch.account.lot_id]) + f"#change-{ch.pk}",
                    "warning",
                    nav="lot_list",
                )
            )

    # Architectural review: intake, and requests I must still take a position on.
    if can(user, "arc.view_all"):
        from django.db.models import Q

        from arc.models import ArcRequest, DecisionVote
        from arc.services import expect_many_recusal_checks, is_recused
        from arc.signoffs import objection_words, open_objections

        expect_many_recusal_checks()
        arc = ArcRequest.objects.for_user(user)
        # BUG-005: requests referred to a board meeting, for the board's vote
        # (read with the intake query when both apply: one query, not two), and
        # every appeal, referred or not (D-APPEAL-CLEAR, owner 2026-12-24).
        board_votes = can(user, "arc.appeal_decide")
        referred_q = Q(state="in_review", referred_stage="review") | Q(state="appeal")
        referred = None
        if can(user, "arc.intake"):
            # 0.48.0: paper reminders for neighbors without a portal login.
            from arc.signoffs import paper_reminders

            by_request: dict = {}
            for reminder in paper_reminders():
                by_request.setdefault(reminder.signoff.arc_request, []).append(reminder)
            for r, due in by_request.items():
                if is_recused(user, r):
                    continue
                out.append(
                    Item(
                        "Architectural review",
                        f"Mail a paper reminder: request #{r.pk} · {r.title}",
                        f"{len(due)} neighbor{'' if len(due) == 1 else 's'} without a portal "
                        "login: print the acknowledgment form and mail it",
                        # Without the plans and photos, like the copy the portal mails.
                        reverse("arc_signoff_form", args=[r.pk]) + "?files=0",
                        "info",
                    )
                )
            if can(user, "arc.paper_confirm"):
                # 0.71.0: a paper form emailed to the Inbox waits for a check.
                from arc.paper import waiting_requests

                waiting = waiting_requests()
                for r in arc.filter(pk__in=waiting) if waiting else []:
                    if is_recused(user, r):
                        continue
                    out.append(
                        Item(
                            "Architectural review",
                            f"Paper form received: request #{r.pk} · {r.title}",
                            "Check what the scanned form shows before it counts",
                            reverse("arc_detail", args=[r.pk]) + "#paper-forms",
                            "info",
                        )
                    )
            batch = list(
                arc.filter(Q(state="submitted") | (referred_q if board_votes else Q(pk__in=[])))
            )
            if board_votes:
                referred = [r for r in batch if r.state != "submitted"]
            # WD-BOARD-029: the completeness check is one role's to-do (the
            # manager when one serves); the others with the permission may
            # still take it on the page, and see who it is waiting on there.
            from arc.services import does_intake, intake_task

            submitted = [r for r in batch if r.state == "submitted"]
            task = intake_task() if submitted else ""
            from arc import check_in

            for r in submitted:
                if is_recused(user, r) or not does_intake(user, r):
                    continue
                out.append(
                    Item(
                        "Architectural review",
                        f"Request #{r.pk} · {r.title}",
                        check_in.words(r) + task,
                        reverse("arc_detail", args=[r.pk]),
                        "info",
                    )
                )
        if can(user, "arc.decide"):
            # Owner 2026-12-01: two matching votes decide; a reviewer who has
            # voted in this round has nothing more to do here.
            taken = set(
                DecisionVote.objects.filter(
                    voter=user, stage="review", round=F("request__review_round")
                ).values_list("request_id", flat=True)
            )
            # Owner 2026-12-09 (0.88.0): a committee member not recused keeps
            # their vote when the request is referred to a board meeting.
            to_vote = [
                r
                for r in arc.filter(state="in_review").order_by("review_due_on")
                if r.pk not in taken and not is_recused(user, r)
            ]
            objecting = open_objections(r.pk for r in to_vote)
            for r in to_vote:
                out.append(
                    Item(
                        "Architectural review",
                        f"Request #{r.pk} · {r.title}",
                        "Your vote is needed"
                        + (
                            f" · decision due {short_date(r.review_due_on)}"
                            if r.review_due_on
                            else ""
                        )
                        + (f" · {objection_words(objecting[r.pk])}" if r.pk in objecting else ""),
                        reverse("arc_detail", args=[r.pk]),
                        _due_tone(r.review_due_on, today),
                        r.review_due_on,
                    )
                )
            # D119: a township permit the owner sent, waiting for the check.
            to_check = [
                r
                for r in arc.filter(state="permit_review").order_by("state_changed_at")
                if not is_recused(user, r)
            ]
            objecting = open_objections(r.pk for r in to_check)
            for r in to_check:
                out.append(
                    Item(
                        "Architectural review",
                        f"Request #{r.pk} · {r.title}",
                        "Check the township permit and give the full approval"
                        + (f" · {objection_words(objecting[r.pk])}" if r.pk in objecting else ""),
                        reverse("arc_detail", args=[r.pk]) + "#permit",
                        "warning",
                    )
                )
        if board_votes:
            # BUG-005: referred to a board meeting, the board members who may
            # decide it (eligible_ids: not recused) are asked for their vote
            # until it is decided.
            from arc.services import may_decide

            if referred is None:
                referred = list(arc.filter(referred_q))
            referred.sort(key=lambda r: (r.referred_at is None, r.referred_at, r.pk))
            objecting = open_objections(r.pk for r in referred)
            votes = set(
                DecisionVote.objects.filter(
                    request__in=[r.pk for r in referred], voter=user
                ).values_list("request_id", "stage", "round")
            )
            for r in referred:
                stage = "appeal" if r.state == "appeal" else "review"
                voted = (r.pk, stage, r.review_round) in votes
                if voted or not may_decide(user, r, stage):
                    continue
                if stage == "review" and can(user, "arc.decide"):
                    continue  # asked above as a committee member (no minutes needed)
                out.append(
                    Item(
                        "Architectural review",
                        f"Request #{r.pk} · {r.title}",
                        (
                            "An owner appealed: read their reason and vote"
                            if r.referred_stage != stage
                            else "Your vote is needed at the board meeting"
                            + (" (appeal)" if stage == "appeal" else "")
                        )
                        + (f" · {objection_words(objecting[r.pk])}" if r.pk in objecting else ""),
                        reverse("arc_detail", args=[r.pk]) + "#votes",
                        "warning",
                    )
                )

    # D-ARC-ACK (owner 2026-12-04): approvals waiting for the home's
    # acknowledgment (owner side), and the board's follow-up.
    if can(user, "arc.submit") or can(user, "arc.configure") or can(user, "mail.print"):
        from arc import approval_notice

        out.extend(approval_notice.my_items(user))

    # Follow-ups due (today or earlier) and owner responses to review.
    if can(user, "violation.manage"):
        from compliance.models import Violation

        v = Violation.objects.for_user(user)
        for x in v.filter(follow_up_on__lte=today).exclude(state__in=FOLLOW_UP_ENDED["violation"]):
            if own(x):
                continue
            out.append(
                Item(
                    "Violations",
                    f"{x} ({x.lot.label})",
                    f"Follow up due {short_date(x.follow_up_on)}",
                    reverse("violation_detail", args=[x.pk]),
                    _due_tone(x.follow_up_on, today),
                    x.follow_up_on,
                )
            )
        # One read for both: this runs on every page.
        for x in v.filter(state__in=["responded", "hearing"]).annotate(
            answered_at=Max("responses__created_at")
        ):
            if own(x):
                continue
            answered = x.answered_at is not None and x.answered_at > x.state_changed_at
            day = short_date(x.hearing_at) if x.hearing_at else ""
            if x.state == "responded":
                detail = "The owner responded"
            elif x.hearing_at and x.hearing_at <= timezone.now():
                detail = f"The hearing was {day}: record the board's decision"
            elif answered:
                detail = "The owner answered" + (f"; the hearing is {day}" if day else "")
            else:
                continue
            out.append(
                Item(
                    "Violations",
                    f"{x} ({x.lot.label})",
                    detail,
                    reverse("violation_detail", args=[x.pk]),
                    "info",
                )
            )
    from core import features

    if features.enabled("consents"):
        from governance.elections import consents_awaiting

        for c in consents_awaiting(user):
            out.append(
                Item(
                    "Resolutions and policies",
                    c.title,
                    "Waiting for your written approval or decline",
                    reverse("consent_detail", args=[c.pk]),
                    "warning",
                    decision=("resolution_consent", c.pk),
                )
            )
    # 0.90.0 (D195): action items from a meeting, assigned to me.
    from governance import live_chair

    for action in live_chair.my_actions(user):
        out.append(
            Item(
                "Board agenda",
                action.text,
                "Action item from the meeting of "
                + short_date(timezone.localtime(action.meeting.starts_at).date()),
                reverse("action_item", args=[action.pk]),
                _due_tone(action.due_on, today),
                action.due_on,
            )
        )
    # D124: the board agenda (board members only; private items are the
    # board's, so their titles may show here).
    out += _minutes_to_finish_items(user) + _minutes_to_approve_items(user)
    if can(user, "agenda.decide"):
        from governance import agenda
        from governance.models_agenda import TopicRequest, TopicRequestState

        # 0.88.0 (owner 2026-12-08 audit): an owner's topic request waits for
        # the board to put it on an agenda, answer or decline it; not on the
        # asker's own home's (D65).
        for t in (
            TopicRequest.objects.for_user(user)
            .filter(state=TopicRequestState.SUBMITTED, agenda_item__isnull=False)
            .select_related("lot")
            .order_by("created_at")
        ):
            if own(t):
                continue
            out.append(
                Item(
                    "Board agenda",
                    f"Topic request: {t.title} ({t.lot.label})",
                    "An owner asked for a meeting topic: add it to an agenda, answer or decline it",
                    reverse("agenda_item", args=[t.agenda_item_id]),
                    "info",
                )
            )

        for d in agenda.awaiting_signature(user):
            out.append(
                Item(
                    "Board agenda",
                    d.item.title,
                    "Written consent: approve or object by "
                    + short_date(timezone.localtime(d.closes_at).date()),
                    reverse("agenda_item", args=[d.item_id]),
                    "warning",
                    timezone.localtime(d.closes_at).date(),
                    decision=("board_consent", d.pk),
                )
            )
        for item, why in agenda.offline_waiting(user):
            out.append(
                Item(
                    "Board agenda",
                    item.title,
                    "A reply needs a second board member"
                    if why == "reply"
                    else "Discussed offline: add your comment",
                    reverse("agenda_item", args=[item.pk]),
                    "info",
                    item.offline_until,
                    decision=("agenda_reply", item.pk) if why == "reply" else (),
                )
            )
        # The guided meeting (D-LIVE): votes the chair recorded for me by
        # phone wait for my Confirm or dispute; a dispute waits for another
        # board member and blocks those minutes' approval.
        from governance import live_meeting

        mine = live_meeting.phone_votes_to_answer(user)
        if mine:
            out.append(
                Item(
                    "Board agenda",
                    "Confirm the votes the chair recorded for you",
                    f"{len(mine)} vote{'s' if len(mine) != 1 else ''} said by phone at a "
                    "meeting: confirm, or say it's not what you said",
                    reverse("phone_votes"),
                    "warning",
                )
            )
        for answer in live_meeting.disputes_waiting(user):
            out.append(
                Item(
                    "Board agenda",
                    "A vote recorded by phone is disputed",
                    "Settle it (correct the minutes, or a new vote) before the minutes of "
                    + short_date(timezone.localtime(answer.meeting.starts_at).date())
                    + " are approved",
                    reverse("phone_votes") + f"#dispute-{answer.pk}",
                    "danger",
                )
            )
    if can(user, "collections.manage"):
        from ledger.models import CollectionCase

        for c in (
            CollectionCase.objects.for_user(user)
            .filter(follow_up_on__lte=today)
            .exclude(state__in=FOLLOW_UP_ENDED["collection"])
            .select_related("lot")
        ):
            if own(c):
                continue
            out.append(
                Item(
                    "Collections",
                    f"{c} ({c.lot.label})",
                    f"Follow up due {short_date(c.follow_up_on)}",
                    reverse("collection_detail", args=[c.pk]),
                    _due_tone(c.follow_up_on, today),
                    c.follow_up_on,
                )
            )
    if can(user, "collections.manage") or can(user, "collections.refer"):
        # 0.55.0: a step of the collection policy due on a home.
        from ledger import collection_policy

        out.extend(collection_policy.my_items(user, today))
        from ledger import late_fee_auto

        out.extend(late_fee_auto.my_items(user))
    if can(user, "collections.manage"):
        # Owner 2026-12-02: former owners who still owe on their old account.
        from ledger import former_owners

        out.extend(former_owners.my_items(user, today))
    if can(user, "history.view_own"):
        # #654: what a former owner still owes on their own old account.
        from community.account_views import former_debts
        from core.money import format_cents

        for label, cents in former_debts(user):
            out.append(
                Item(
                    "My home",
                    f"You still owe {format_cents(cents)} for {label}",
                    "On your account from before the sale: see how to pay it",
                    reverse("my_history"),
                    "warning",
                    nav="my_history",
                    icon="wallet",
                )
            )
    if can(user, "workorder.manage"):
        from operations.models import WorkOrder

        for w in WorkOrder.objects.filter(follow_up_on__lte=today).exclude(
            state__in=FOLLOW_UP_ENDED["work_order"]
        ):
            out.append(
                Item(
                    "Work orders",
                    str(w),
                    f"Follow up due {short_date(w.follow_up_on)}",
                    reverse("work_order_detail", args=[w.pk]),
                    _due_tone(w.follow_up_on, today),
                    w.follow_up_on,
                )
            )
    # D-INSPECT: inspection rounds due and findings waiting for a work order.
    if can(user, "inspection.record"):
        from operations import inspections as _inspections

        out.extend(_inspections.my_items(user, today))
    # Renewals (D72): policies, vendors' certificates and contract deadlines
    # within their reminder rules; with the feature off, vendors' insurance
    # stays on Vendors as before.
    from core.features import enabled as _feature_on

    if _feature_on("renewals"):
        from documents import renewals

        out.extend(renewals.my_items(user, today))
    elif can(user, "vendor.manage"):
        from operations.models import Vendor

        for vendor in Vendor.objects.filter(
            active=True,
            insurance_expires_on__isnull=False,
            insurance_expires_on__lte=today + datetime.timedelta(days=30),
        ):
            gone = vendor.insurance_expires_on < today
            out.append(
                Item(
                    "Vendors",
                    f"{vendor.name}: insurance {'expired' if gone else 'expires'} "
                    f"{short_date(vendor.insurance_expires_on)}",
                    "Ask for a new certificate",
                    reverse("vendor_detail", args=[vendor.pk]),
                    "danger" if gone else "warning",
                    vendor.insurance_expires_on,
                )
            )
    if _feature_on("records_retention"):
        from documents import retention

        out.extend(retention.my_items(user, today))
    # Incident response (D108): each open incident for whoever works it.
    from core import incidents

    out.extend(incidents.my_items(user))
    # Vendor onboarding (D79): reviews, expired links, older vendors to complete.
    from operations.vendor_onboarding import my_items as vendor_onboarding_items

    out.extend(vendor_onboarding_items(user))
    # Vendor tax forms (0.55): W-9s to request, and in January the 1099s.
    from ledger.books.tax import my_items as tax_items
    from operations.vendor_onboarding import w9_my_items

    out.extend(w9_my_items(user, today))
    out.extend(tax_items(user, today))
    # Recurring deadlines (Board tasks tab): hidden with the "compliance" feature.
    from core.features import enabled as feature_on

    if can(user, "compliance.manage") and feature_on("compliance"):
        from operations.services import due_soon

        for c in due_soon(today):
            out.append(
                Item(
                    "Recurring deadlines",
                    c.title,
                    f"{'Overdue since' if c.due_on < today else 'Due'} {short_date(c.due_on)}",
                    reverse("tasks") + "?tab=deadlines",
                    _due_tone(c.due_on, today),
                    c.due_on,
                    nav="tasks",
                )
            )
    if can(user, "records_request.manage"):
        from governance.models import RecordsRequest
        from governance.services import requester_homes

        rows = [
            r
            for r in RecordsRequest.objects.for_user(user)
            .filter(state__in=["submitted", "in_progress"])
            .select_related("requester")
            if not own(r)
        ]
        homes = requester_homes([r.requester_id for r in rows])
        for r in rows:
            # 0.88.0 (owner 2026-12-08): who asked, and their home.
            home = ", ".join(lot.label for lot in homes.get(r.requester_id, []))
            step = "Acknowledge it" if r.state == "submitted" else "Provide the records"
            out.append(
                Item(
                    "Records requests",
                    f"Records request #{r.pk} ({_asked(r.requester.display_name, home)})",
                    f"{step} · "
                    + (
                        f"{'Overdue since' if r.due_on < today else 'Due'} {short_date(r.due_on)}"
                        if r.due_on
                        else "No due date"
                    ),
                    reverse("records_request_detail", args=[r.pk]),
                    _due_tone(r.due_on, today),
                    r.due_on,
                )
            )
    # Resale certificates (68 Pa.C.S. § 5407): owner 2026-12-08 (0.88.0), a
    # request missed by the board and the manager. Whoever may prepare and
    # issue it (resale.manage), never on their own home (D65), with the
    # statutory deadline.
    if can(user, "resale.manage"):
        from ledger.models import ResaleRequest

        waiting = list(
            ResaleRequest.objects.for_user(user)
            .filter(state__in=["submitted", "in_progress"])
            .select_related("lot")
            .order_by("due_on", "created_at")
        )
        ResaleRequest.fill_numbers(waiting)
        for r in waiting:
            if own(r):
                continue
            step = "Start preparing it" if r.state == "submitted" else "Issue the certificate"
            if r.payoff_only:
                step = "Check it and issue it"
            when = (
                f"{'Overdue since' if r.due_on < today else 'Due'} {short_date(r.due_on)}"
                if r.due_on
                else "No due date"
            )
            out.append(
                Item(
                    "Resale certificates",
                    f"{r.doc_name} {r.number_label} ({_asked(r.requester_name, r.lot.label)})",
                    f"{step} · {when}",
                    reverse("resale_detail", args=[r.pk]),
                    _due_tone(r.due_on, today),
                    r.due_on,
                )
            )
    if can(user, "task.manage") and roles.person_id:
        from operations.models import BoardTask

        for t in BoardTask.objects.unscoped("items for: board tasks").filter(
            status="open", assignee_id=roles.person_id
        ):
            out.append(
                Item(
                    "Tasks",
                    t.title,
                    f"Due {short_date(t.due_date)}" if t.due_date else "Assigned to you",
                    reverse("tasks"),
                    _due_tone(t.due_date, today),
                    t.due_date,
                )
            )

    # Reservations, access review (Milestone 4).
    if can(user, "reservation.manage"):
        from community.reservations import staff_items

        pending, flagged = staff_items(user)
        # 0.72.0: a committee canceled the event a booking was for.
        for r in flagged:
            if own(r):
                continue
            out.append(
                Item(
                    "Common area bookings",
                    f"Event canceled: {r.area.name} ({r.lot.label})",
                    f"Cancel or keep the booking · {timezone.localtime(r.starts_at):%b %-d}",
                    reverse("reservation_detail", args=[r.pk]),
                    "warning",
                    timezone.localdate(r.starts_at),
                    nav="reservations",
                )
            )
        for r in pending:
            if own(r):
                continue
            out.append(
                Item(
                    "Common area bookings",
                    f"Booking: {r.area.name} ({r.lot.label})",
                    f"Confirm or decline · {timezone.localtime(r.starts_at):%b %-d, %-I:%M %p}",
                    reverse("reservation_detail", args=[r.pk]),
                    "warning",
                    timezone.localdate(r.starts_at),
                    nav="reservations",
                )
            )
    if can(user, "invite.send"):
        # D59: signed in once but never added a passkey or app, so they cannot
        # get back in; the board sends a new setup link or starts a reset.
        from accounts.services import STUCK_WITHOUT_AUTHENTICATOR_DAYS, stuck_logins
        from accounts.setup_requests import open_requests

        # D62: asked for one themselves on Can't sign in?
        asked = set()
        for person, asked_at in open_requests():
            asked.add(person.pk)
            out.append(
                Item(
                    "People",
                    f"{person.display_name} asked for a new setup link",
                    f"From Can't sign in? on {short_date(timezone.localdate(asked_at))}: "
                    "send it from their page if you know it's them",
                    reverse("person_detail", args=[person.pk]),
                    "warning",
                    nav="people",
                )
            )
        for person in stuck_logins():
            if person.pk in asked:
                continue
            out.append(
                Item(
                    "People",
                    f"{person.display_name} can't sign in yet",
                    f"No passkey or app after {STUCK_WITHOUT_AUTHENTICATOR_DAYS} days: "
                    "send a new setup link or start a sign-in reset",
                    reverse("person_detail", args=[person.pk]),
                    "warning",
                    nav="people",
                )
            )
        # Roll-out (0.55): owners who haven't signed up some days after
        # their first invitation (count only).
        from accounts.rollout import board_items as rollout_items

        out.extend(rollout_items(user))
        # Transfer to new owner (owner 2026-12-01): a new owner who could
        # not be invited (no email, no printed letter yet).
        from community.transfer_flow import board_items as transfer_items

        out.extend(transfer_items(user))
    if can(user, "access_review.record"):
        from accounts.access_review import REVIEW_EVERY_DAYS, is_due

        if is_due():
            out.append(
                Item(
                    "People",
                    "Quarterly access review",
                    f"Review every login's access (due every {REVIEW_EVERY_DAYS} days)",
                    reverse("access_review"),
                    "warning",
                    nav="access_review",
                )
            )
    if can(user, "payments.double_check"):
        # D169: possible double payments, for the treasurer.
        from ledger import double_payments

        out.extend(double_payments.my_items(user, roles))
    if can(user, "payments.manage"):
        out.extend(_online_payment_items(user, roles))
        # Automatic payments above the review limit (D47).
        from payments.autopay_review import board_items as autopay_review_items

        out.extend(autopay_review_items(user))
        # Automatic payments that didn't go through and are unresolved (D74).
        from payments.autopay import board_failure_items

        out.extend(board_failure_items(user))
        # Opening balances to load before the first automatic payments (#652).
        from payments import opening_hold

        out.extend(opening_hold.my_items(user))
    # A Stripe difference proposed for closing, waiting for a second board
    # member (D-STRIPE-CLOSE).
    if can(user, "payments.difference_confirm"):
        from payments.differences import board_items as difference_items

        out.extend(difference_items(user))
    # Refund requests for online payments (D-REFUND-REQUEST): one to approve,
    # or an approved refund to make in the Stripe Dashboard.
    if can(user, "payments.manage") or can(user, "payments.refund_approve"):
        from payments.refund_requests import board_items as refund_request_items

        out.extend(refund_request_items(user))
    # Disbursements (D52): approvals, checks to write, refunds owed, surplus.
    if can(user, "disbursement.propose") or can(user, "disbursement.approve"):
        from ledger.disbursements import board_items

        out.extend(board_items(user))
    # Reversing an owner's charge proposed by the manager (D146).
    if can(user, "ledger.reverse_charge"):
        from ledger.charge_reversals import board_items as reversal_items

        out.extend(reversal_items(user))
    # Bad-debt write-offs waiting for a board member other than the proposer
    # (owner report 2026-12-12: a proposal reached nobody).
    if can(user, "writeoff.approve"):
        from ledger.writeoffs import board_items as writeoff_items

        out.extend(writeoff_items(user))
    # Capital contribution exemptions waiting for a second board member (0.55.0).
    if can(user, "capital_contribution.decide"):
        from ledger.capital_contribution import board_items as contribution_items

        out.extend(contribution_items(user))
    # Books and close (D70): exceptions, second agreements and reopens.
    if can(user, "anomaly.decide"):
        from ledger.anomalies import board_items as anomaly_items

        out.extend(anomaly_items(user))
    if can(user, "disbursement.propose"):
        from ledger.reserve_minimum import board_items as reserve_items

        out.extend(reserve_items(user))
    # Investments (0.54.0): a purchase waiting for a second board member, and
    # holdings maturing within the board's lead time.
    if can(user, "investments.manage") or can(user, "investments.approve"):
        from ledger.investments import board_items as investment_items

        out.extend(investment_items(user))
    if can(user, "books.code") or can(user, "books.close"):
        from ledger.books.close import board_items as books_items

        out.extend(books_items(user))
    # A correction to a locked opening balance waiting for a second board
    # member's agreement (2026-12-12 sweep).
    if can(user, "books.difference_agree"):
        from ledger.books.opening import board_items as opening_items

        out.extend(opening_items(user))
    if can(user, "community.manage_rules"):
        from core.ai import board_items as gemini_plan_items

        out.extend(gemini_plan_items(user))
    # The official reporting basis (D138): a change waiting for a second board member.
    if can(user, "books.basis_change"):
        from ledger.books.basis import board_items as basis_items

        out.extend(basis_items(user))
    # Adjusting journal entries and charge-backs waiting for a second board member (0.54.0).
    if can(user, "books.journal_approve"):
        from ledger.books.adjustments import board_items as journal_items

        out.extend(journal_items(user))
    if can(user, "chargeback.approve"):
        from ledger.chargebacks import board_items as chargeback_items

        out.extend(chargeback_items(user))
    # Finance extras (0.55): a loan between funds to approve or a repayment
    # due, the petty cash count and replenishment, a reserve study to apply.
    if can(user, "interfund.approve") or can(user, "interfund.record"):
        from ledger.interfund import board_items as loan_items

        out.extend(loan_items(user))
    if can(user, "petty_cash.manage"):
        from ledger.petty_cash import board_items as petty_items

        out.extend(petty_items(user))
    if can(user, "reserves.manage"):
        from ledger.reserve_import import board_items as study_items

        out.extend(study_items(user))
        from ledger.year_end import board_items as transfer_items

        out.extend(transfer_items(user))
    # Starting the books where the history ends: a request waiting for a second board member.
    if can(user, "books.start_from_history"):
        from ledger.books.start_history import board_items as start_items

        out.extend(start_items(user))
    # D-HISTORY-CLOSE: closing the history waits for a second board member.
    if can(user, "books.close"):
        from ledger.books.close_history import board_items as history_close_items

        out.extend(history_close_items(user))
    # Finance gaps (D75-D77): special assessment notices, payment plans to
    # approve or with a missed installment, reimbursements to approve or pay.
    from core import features as _features

    if _features.enabled("special_assessments"):
        from ledger.special_assessments import board_items as sa_items

        out.extend(sa_items(user))
    # Historic data (D129): corrections from a later package to decide.
    from ledger.historic.services import board_items as historic_items

    out.extend(historic_items(user))
    if _features.enabled("payment_plans") and can(user, "collections.manage"):
        from ledger.payment_plans import board_items as plan_items

        out.extend(plan_items(user))
    if _features.enabled("reimbursements"):
        from operations.reimbursements import board_items as claim_items

        out.extend(claim_items(user))
    # Entries moved between ownership accounts, to check (fixres BUG-003).
    if can(user, "ledger.manage"):
        from ledger.models import EntryMoveNotice

        for n in (
            EntryMoveNotice.objects.for_user(user)
            .filter(checked_at__isnull=True)
            .select_related("lot")
            .order_by("created_at")
        ):
            out.append(
                Item(
                    "Finance overview",
                    f"{n.lot.label}: {n.count} entr{'y' if n.count == 1 else 'ies'}"
                    " moved to another account",
                    f"From account {n.from_accounts} to account {n.to_accounts} after an"
                    " ownership date changed. Check that none was placed on purpose, such as"
                    " a seller's settlement check.",
                    reverse("lot_ledger", args=[n.lot_id]) + "#moved",
                    "warning",
                    timezone.localdate(n.created_at),
                    nav="ledger_home",
                )
            )
    from ledger.go_live import board_items as first_charge_items

    out.extend(first_charge_items(user))
    # The monthly charge missed a month (D48): stays until it is posted.
    if can(user, "ledger.manage"):
        from ledger import autopost

        missed = autopost.missed()
        if missed:
            out.append(
                Item(
                    "Finance overview",
                    f"{missed['title']}: post it now",
                    f"{missed['reason_text']}. Homes already charged are skipped.",
                    reverse("ledger_home") + autopost.POST_ANCHOR,
                    "danger",
                    missed["month"],
                    nav="ledger_home",
                    action_label="Post it now",
                    action_url=reverse("ledger_home") + autopost.POST_ANCHOR,
                )
            )
    if can(user, "community.manage_rules"):
        from community import setup

        # The setup wizard (D51) until a run is finished, and while a rerun is
        # open: one banner for the one job, with the rules still missing a
        # value or citation in it (WT-004).
        missing = len(setup.open_rules())
        rules_text = (
            f"{missing} rule{'' if missing == 1 else 's'} missing a value or citation"
            if missing
            else ""
        )
        if setup.needs_finishing():
            # One count, the same words as Settings and the wizard (0.69.0).
            prog = setup.progress(setup.current_run())
            left = prog["all"]["left"]
            parts = [prog["text"].rstrip(".") if left else "review and finish"]
            if rules_text:
                parts.append(rules_text)
            out.append(
                Item(
                    "Setup",
                    # A short title, the counts under it, one plain verb
                    # (b068, WP-BOARD-007).
                    "Finish the Setup guide",
                    (lambda t: t[:1].upper() + t[1:])("; ".join(parts)) + ".",
                    reverse("settings_hub") + "#setup",
                    "warning",
                    nav="settings_hub",
                    action_label="Continue setup",
                    action_url=reverse("settings_hub") + "#setup",
                )
            )
        elif missing:
            out.append(
                Item(
                    "Setup",
                    f"{missing} governing rule{' needs' if missing == 1 else 's need'}"
                    " a value or citation",
                    "Settings that need attention",
                    reverse("setup_needs"),
                    "warning",
                )
            )
        # D177: what a sole board member completed alone, once, for the
        # next board member to read and acknowledge.
        from core import sole_board

        done_alone = sole_board.unacknowledged(user)
        if done_alone:
            out.append(
                Item(
                    "Security",
                    "Done alone by the sole board member",
                    f"{len(done_alone)} step{'s' if len(done_alone) != 1 else ''} completed "
                    "alone before a second board member was seated: read and acknowledge.",
                    reverse("sole_board"),
                    "warning",
                    action_label="Read the list",
                    action_url=reverse("sole_board"),
                )
            )
        # WD-BOARD-009 (0.68.0): "fewer than two people can act" is a
        # condition, not a task: the board dashboard's Association health card
        # (core.dashboard_zones.association_health), never an item here.
    # ARC coverage (backlog, 0.47.0 simulation): an open request that fewer
    # reviewers not recused may decide than decisions are required (the
    # applicant is a reviewer, the others are neighbors): the board, who
    # appoint reviewers, is asked to appoint another.
    if can(user, "role.arc_reviewer.manage"):
        from arc import services as arc_services

        for req, eligible, need in arc_services.reviewer_shortfalls():
            # Owner 2026-12-08 (0.88.0): ask for another reviewer first; the
            # board meeting only if still short near the review deadline.
            when = arc_services.referral_date(req) if req.state == "in_review" else None
            out.append(
                Item(
                    "Setup",
                    f"ARC request #{req.pk} needs another reviewer ({eligible} of {need} eligible)",
                    "Reviewers who applied or own or live at the home or a neighboring one are"
                    " recused. Appoint another ARC reviewer from their page under People."
                    + (
                        f" If it is still short on {short_date(when)}, it goes to the next"
                        " board meeting."
                        if when
                        else ""
                    ),
                    reverse("arc_detail", args=[req.pk]),
                    "warning",
                    nav="my_items",
                    action_label="Appoint a reviewer",
                    action_url=reverse("people"),
                )
            )
    # Own matters (D65): a board member's own matter that no other person
    # with two-step sign-in can take up waits for another board member.
    for label, matter, url_name in conflicts.coverage_gaps(user):
        url = reverse(url_name, args=[matter.pk]) if url_name else reverse("my_items") + "#coverage"
        out.append(
            Item(
                "Setup",
                f"Only you can act on {own_matter_title(label, matter)} and it's your own"
                " \u2014 another board member is needed",
                "Board members don't advance their own home's matters. Invite or seat another"
                " board member (with two-step sign-in) to handle it.",
                url,
                "warning",
                nav="my_items",
            )
        )
    if can(user, "person.manage"):
        from community.models import BoardSeat, Lot

        # D40: every home is shown by its address, so one without is a gap.
        blank = [lot for lot in Lot.objects.for_user(user) if not lot.has_address]
        if blank:
            out.append(
                Item(
                    "Setup",
                    f"{len(blank)} home{' has' if len(blank) == 1 else 's have'}"
                    " no address recorded",
                    "Homes are shown by address. Missing: "
                    + ", ".join(lot.label for lot in blank[:10])
                    + (" and more" if len(blank) > 10 else ""),
                    reverse("lot_list"),
                    "warning",
                    nav="lot_list",
                )
            )

        for seat in BoardSeat.objects.for_user(user).past_term_end().select_related("person"):
            out.append(
                Item(
                    "Setup",
                    f"{seat.person.display_name}'s board term has ended",
                    f"The term was due to end on {short_date(seat.term_end)}. If a successor"
                    " has been elected, end this seat.",
                    reverse("person_detail", args=[seat.person_id]),
                    "warning",
                    nav="people",
                )
            )

    # Homeowner side: "The board asked you for more information" is gone
    # (owner 2026-12-08: the board asks in the thread; its reply email says so).
    if g & {policy.OWNER}:
        from compliance.models import Violation

        # Only the homes they have today: a former owner has nothing to do.
        for v in own_records(Violation.objects.for_user(user), user).filter(
            state__in=["noticed", "hearing"], lot_id__in=roles.account_lot_ids
        ):
            if v.state == "hearing":
                detail = (
                    f"Hearing {short_date(v.hearing_at)}, {v.hearing_place}"
                    if v.hearing_at
                    else "A hearing is scheduled: see the notice"
                )
            elif v.cure_by:
                detail = f"Please fix by {short_date(v.cure_by)}"
            else:
                detail = "Please review and respond"
            out.append(
                Item(
                    "My home",
                    f"Notice: {v.get_category_display()}",
                    detail,
                    reverse("violation_detail", args=[v.pk]),
                    _due_tone(v.cure_by, today),
                    v.cure_by,
                    nav="violations?mine=1",
                )
            )
    if can(user, "arc.submit") and roles.owned_lot_ids:
        from arc.models import NEIGHBOR_VISIBLE_STATES, ArcRequest, SignoffRequest

        # My own drafts, not sent yet (only an owner of the lot can send one).
        for r in (
            own_records(ArcRequest.objects.for_user(user), user)
            .filter(state="draft", lot_id__in=roles.owned_lot_ids)
            .order_by("created_at")
        ):
            out.append(
                Item(
                    "My home",
                    f"Finish your request #{r.pk}",
                    f"{r.title}: add plans or photos, then send it on",
                    reverse("arc_detail", args=[r.pk]) + "#steps",
                    "info",
                    nav="arc_list?mine=1",
                    icon="pencil",
                )
            )
        # Owner 2026-12-01: sent back for changes; revise and send it again.
        for r in own_records(ArcRequest.objects.for_user(user), user).filter(
            state="changes_requested", lot_id__in=roles.owned_lot_ids
        ):
            out.append(
                Item(
                    "My home",
                    f"Revise and send again: request #{r.pk}",
                    f"{r.title}: the committee asked for changes; read their comments",
                    reverse("arc_detail", args=[r.pk]) + "#changes",
                    "warning",
                    nav="arc_list?mine=1",
                    icon="pencil",
                )
            )
        # D119: an approval that waits for the township permit.
        for r in own_records(ArcRequest.objects.for_user(user), user).filter(
            state="approved_pending_permit", lot_id__in=roles.owned_lot_ids
        ):
            out.append(
                Item(
                    "My home",
                    f"Upload the township permit for #{r.pk}",
                    f"{r.title}: the committee needs the permit before it can approve; "
                    "upload it and press Submit all Permits",
                    reverse("arc_detail", args=[r.pk]) + "#permit",
                    "warning",
                    nav="arc_list?mine=1",
                    icon="pencil",
                )
            )
        # The owner side (SEC-001), also for a board member who owns a lot.
        for so in (
            own_records(SignoffRequest.objects.for_user(user), user)
            .filter(
                lot_id__in=roles.owned_lot_ids,
                state="pending",
                sent_at__isnull=False,
                arc_request__state__in=NEIGHBOR_VISIBLE_STATES,
            )
            .select_related("arc_request__lot")
        ):
            out.append(
                Item(
                    "My home",
                    f"Acknowledge: {so.arc_request.title}",
                    f"Your neighbor at {so.arc_request.lot.label} asks you to review a project",
                    reverse("signoff_detail", args=[so.pk]),
                    "info",
                    # Counted on the owner's ARC page ("Asked of me" tab).
                    nav="arc_list?mine=1",
                )
            )
    # Owners, and a board member without a home who holds a proxy.
    may_vote = can(user, "vote.cast")
    if not may_vote and roles.person_id and can(user, "vote.manage"):
        from governance.elections import holds_proxy

        may_vote = holds_proxy(roles.person_id)
    if may_vote:
        from governance.models import Vote
        from governance.services import ballot_choices_for
        from governance.window import when

        for vote in Vote.objects.filter(status="open", amendment__isnull=True):
            if ballot_choices_for(vote, user)["can_vote"]:
                out.append(
                    Item(
                        "Voting",
                        f"Vote: {vote.title}",
                        f"Vote by {when(vote.closes_at)}"
                        if vote.closes_at
                        else "Your ballot is open",
                        reverse("vote_detail", args=[vote.pk]),
                        "info",
                        timezone.localdate(vote.closes_at) if vote.closes_at else None,
                        nav="voting",
                        icon="vote",
                        side=HOME,
                        # One row with the others on the dashboard (D-MENUS).
                        kind=BALLOT,
                    )
                )
    manages = can(user, "vote.manage")
    if may_vote or manages:
        # Amendment ballots (2026-12-18): one row for all their questions.
        from governance import amendments
        from governance.window import when

        for ballot in amendments.visible_ballots(user).filter(status="open"):
            if roles.person_id and ballot.teller_id == roles.person_id:
                # Paper ballots waiting for this person as the ballot's
                # independent teller (2026-12-18): counts only, never a mark.
                _teller_item(out, ballot, user)
            # Every board member, also one without a home here.
            if manages and amendments.teller_problem(ballot):
                out.append(
                    Item(
                        "Voting",
                        f"Name another teller: {ballot.title}",
                        "The teller can't finish the count of this ballot",
                        reverse("amendment_ballot", args=[ballot.pk]) + "#teller",
                        "warning",
                        None,
                        nav="voting",
                        icon="vote",
                    )
                )
            if not may_vote or amendments.state(ballot) != "open":
                continue
            if amendments.ballot_page(ballot, user)["can_vote"]:
                out.append(
                    Item(
                        "Voting",
                        f"Vote: {ballot.title}",
                        f"Vote by {when(ballot.closes_at)}",
                        amendments.page_url(ballot),
                        "info",
                        timezone.localdate(ballot.closes_at),
                        nav="voting",
                        icon="vote",
                        side=HOME,
                        kind=BALLOT,
                    )
                )
    if can(user, "vote.view") and roles.person_id:
        # Own lots and lots whose proxy this person holds.
        from governance import elections
        from governance.models import ElectionState

        open_or_called_off = elections.voting_or_called_off()
        if can(user, "vote.manage"):  # its meeting was canceled (D-ELECTION-MOVES)
            for e in open_or_called_off:
                if elections.called_off(e) and not elections.must_stand_aside(user, e):
                    out.append(
                        Item(
                            "Voting",
                            f"Choose the new meeting: {e.title}",
                            f"{e.meeting.title} was canceled. The election waits for its new date.",
                            reverse("election_detail", args=[e.pk]) + "#new-meeting",
                            "warning",
                            None,
                            nav="voting",
                            icon="vote",
                        )
                    )
        for election in (e for e in open_or_called_off if e.state == ElectionState.VOTING):
            lots = elections.lots_actor_may_vote_for(election, user)
            if lots:
                from governance.window import when

                deadline = election.voting_closes_at
                out.append(
                    Item(
                        "Voting",
                        f"Election: {election.title}",
                        (f"Vote by {when(deadline)}" if deadline else "Your ballot is open")
                        + (f" ({len(lots)} homes: one ballot each)" if len(lots) > 1 else ""),
                        reverse("election_detail", args=[election.pk]),
                        "info",
                        timezone.localdate(deadline) if deadline else None,
                        nav="voting",
                        icon="vote",
                        side=HOME,
                        # One row with the others on the dashboard (D-MENUS).
                        kind=BALLOT,
                    )
                )
        # Board nominations waiting for this person's answer (0.60.0): gone
        # once they accept or decline, or nominations close.
        for c in elections.open_nominations_for(roles.person_id):
            e = c.election
            out.append(
                Item(
                    "Voting",
                    "Accept or decline your board nomination",
                    f"{e.title}: {e.seats} seat{'s' if e.seats != 1 else ''}, "
                    f"{e.term_years}-year terms. Not on the ballot unless you accept.",
                    reverse("election_detail", args=[e.pk]) + "#candidates",
                    "warning",
                    timezone.localdate(e.nominations_close_at) if e.nominations_close_at else None,
                    nav="voting",
                    icon="vote",
                    side=HOME,
                )
            )
    # --- Votes and elections closing within 48 hours, with their turnout
    # (board and manager, D61) ---
    if can(user, "vote.turnout"):
        from governance.window import closing_soon_items

        for row in closing_soon_items(user):
            out.append(
                Item(
                    "Voting",
                    row["title"],
                    row["detail"],
                    row["url"],
                    "info" if row["quorum_met"] in (True, None) else "warning",
                    row["due"],
                    nav="voting",
                    icon="vote",
                )
            )
    # --- Surveys (M5): open surveys this person is asked to answer ---
    if can(user, "survey.respond"):
        from governance import surveys

        for survey in surveys.waiting_for(user):
            out.append(
                Item(
                    "Voting",
                    f"Survey: {survey.title}",
                    f"Survey waiting for your answer · closes {short_date(survey.closes_on)}",
                    reverse("survey_detail", args=[survey.pk]),
                    "info",
                    survey.closes_on,
                    nav="voting",
                    icon="list",
                    side=HOME,
                    # A survey is answered, never voted (b068, WD-HOME-013).
                    action_label="Answer survey",
                    action_url=reverse("survey_detail", args=[survey.pk]),
                    # One row with the others on the dashboard (D-MENUS).
                    kind=BALLOT,
                )
            )
    # Paper mail (D55): mailings prepared but not marked as mailed.
    if can(user, "mail.print"):
        out.extend(_paper_mail_items(user))
        # Owner notices waiting for approval, and sent ones whose paper
        # letters are not marked mailed (owner 2026-12-07).
        from comms import owner_comms

        out.extend(owner_comms.my_items(user))
        from comms import notice_auto

        out.extend(notice_auto.my_items(user))
    # DocuPost's prepaid balance running low (owner 2026-11-30): the board.
    if policy.BOARD in policy.roles_for(user).groups:
        out.extend(_docupost_balance_items())
        out.extend(_mail_price_items(user))
    if can(user, "ledger.view_own"):
        out.extend(_balance_items(user, roles))
    # D76, D77: the owner's payment plan; the claimant's own reimbursements.
    from core import features as _feat

    if _feat.enabled("payment_plans") and can(user, "payment_plan.acknowledge"):
        from ledger.payment_plans import owner_items as plan_owner_items

        out.extend(plan_owner_items(user))
    if _feat.enabled("reimbursements"):
        from operations.reimbursements import claimant_items

        out.extend(claimant_items(user))
    out.extend(_contact_items(user, roles))
    out.extend(_signin_items(user))
    out.extend(_claude_items(user))
    # Getting started (D73): one entry for the steps nothing above asks for.
    if g & policy.RESIDENTS:
        from community import checklist

        out.extend(checklist.my_items(user))
    if can(user, "sms.opt_in"):
        from community import checklist

        review = checklist.texts_item(user)
        if review is not None:
            out.append(review)
    # 0.55.0: a bank signer who left the board (update the bank).
    if can(user, "signers.manage"):
        from ledger.signers import my_items as signer_items

        out.extend(signer_items(user))
    if can(user, "account_recovery.cancel"):
        out.extend(_recovery_items(user))
    # An automatic payment that didn't go through (D46).
    if can(user, "payments.pay"):
        from payments.autopay import payer_items

        out.extend(payer_items(user))

    # Finance options (D81-D85): each module's own items, only with its
    # feature on (the path check below hides them too).
    out.extend(_finance_option_items(user))
    out.extend(_vendor_review_items(user))
    out.extend(_committee_sender_items(user))
    # D-NOLOGIN (owner 2026-12-17): an owner's request for email or mail,
    # recorded by one board member, waiting for another.
    from community import delivery_requests

    out.extend(delivery_requests.board_items(user))
    # What a committee asked this person's home to bring (owner 2026-12-07).
    from comms.social import assignment_items

    out.extend(assignment_items(user))
    # Emailed replies that arrived after their item closed (association inbox,
    # 0.70.0): the item shows again here; it does not reopen by itself.
    if _feat.enabled("inbox"):
        from comms.threads import after_closed_items

        out.extend(after_closed_items(user))
    # Documents waiting for this person's signature, and the sender's
    # declined envelopes (D121).
    if _feat.enabled("esign"):
        from documents import esign

        out.extend(esign.my_items(user))
    # Board letters (D-LETTERS): wording to agree, signed letters to mail.
    if _feat.enabled("esign") and can(user, "letters.view"):
        from documents import board_letters

        out.extend(board_letters.my_items(user))
    # The Annual Board Letter (D128): write it after the year-end close,
    # approve one another board member sent, sign the approved one.
    if can(user, "letter.manage"):
        from governance import presidents_letter

        out.extend(presidents_letter.my_items(user))
    # Key changes the board may still approve or refuse (D93; review EXP-001 and
    # BUG-001, 0.44.0): in the portal, not only by email.
    from core import credentials

    out.extend(credentials.board_items(user))
    # Delayed-with-notice actions (D111) a board member may agree to or cancel.
    from core import delayed

    out.extend(delayed.board_items(user))
    # Inbox (0.74.0): the person's own snoozed emails that came back and their
    # follow-up reminders that are due (never the waiting count itself).
    from comms import inbox_speed

    out.extend(inbox_speed.my_items(user))
    # D185 (0.86.0): one's own emailed replies held for one to confirm.
    from comms import inbox_staff_reply

    out.extend(inbox_staff_reply.my_items(user))
    # Guarded server tasks waiting for a board member, and a recovery kit to
    # save (D136).
    from core import browser_ops, emergency_sheet, recovery_kit

    out.extend(browser_ops.board_items(user))
    out.extend(browser_ops.update_items(user))
    out.extend(recovery_kit.board_items(user))
    # The printed emergency sheet: out of date, not in its envelope yet, or
    # its handwritten part due for a look (D-EMERGENCY-SHEET).
    out.extend(emergency_sheet.board_items(user))
    # What the portal does by itself and could not finish (D-FAILED-WORK).
    from core import failed_work

    out.extend(failed_work.board_items(user))

    order = {a: i for i, a in enumerate(AREAS)}
    out.sort(key=lambda i: (order.get(i.area, 99), not i.overdue, i.due or datetime.date.max))
    from core import features

    states = features.states()  # one query, not one per item (optimization A9)
    # Each address resolved once (D-SPEED-NAV): many items share a page.
    shown: dict[str, bool] = {}

    def on(url: str) -> bool:
        path = url.split("?", 1)[0]
        if path not in shown:
            shown[path] = features.path_enabled(path, states_=states)
        return shown[path]

    return [i for i in out if on(i.url)]


def _minutes_to_finish_items(user) -> list[Item]:
    """Minutes their chair can't finish, for a member who may (``to_finish`` asks its own
    permission, not the one to decide agenda items, #597)."""
    from governance import live_minutes

    return [
        Item(
            "Board agenda",
            "Check and send the minutes of "
            + short_date(timezone.localtime(minutes.meeting.starts_at).date()),
            live_minutes.finish_reason(minutes),
            reverse("live_minutes", args=[minutes.meeting_id]),
            "warning",
        )
        for minutes in live_minutes.to_finish(user)
    ]


def _minutes_to_approve_items(user) -> list[Item]:
    """0.90.0 (D195): minutes waiting for my approval on my own device (``waiting_for`` asks
    its own permission too)."""
    from governance import live_minutes

    return [
        Item(
            "Board agenda",
            "Approve the minutes of "
            + short_date(timezone.localtime(minutes.meeting.starts_at).date()),
            "Read them and approve on your own device; published at a majority"
            if minutes.mode == "now"
            else "In the next packet: approve them at the next meeting",
            reverse("live_minutes", args=[minutes.meeting_id]),
            "warning",
            # Left for the next meeting, they are not a decision to take now.
            decision=("live_minutes", minutes.pk) if minutes.mode == "now" else (),
        )
        for minutes in live_minutes.waiting_for(user)
    ]


def _committee_sender_items(user) -> list[Item]:
    """A committee's proposed sender name waiting for the board (0.72.1): every
    committee's waiting proposal for a board member with committee.manage,
    except one they proposed themselves (the proposer never decides)."""
    if not policy.can(user, "committee.manage"):
        return []
    from governance.models import CommitteeSenderProposal

    rows = (
        CommitteeSenderProposal.objects.filter(decided_at__isnull=True)
        .exclude(proposed_by=user)
        .select_related("committee")
        .order_by("proposed_at", "id")
    )
    return [
        Item(
            "Committees",
            f"Sender name proposed for {p.committee.name}: {p.name}",
            "Accept or decline",
            f"{reverse('committee_manage', args=[p.committee_id])}#committee-settings",
            "warning",
        )
        for p in rows
    ]


def _vendor_review_items(user) -> list[Item]:
    """Community vendor reviews waiting for this board member (D140): each new
    review, new business or edit (also on "Decisions waiting for you"), and each
    reported review. Never one's own household's review."""
    from core import conflicts, features

    if not features.enabled("vendor_reviews") or not policy.can(user, "vendor_review.moderate"):
        return []
    from community import vendor_reviews

    url = reverse("vendor_review_moderation")
    out: list[Item] = []
    for review in vendor_reviews.awaiting_decision(user):
        if conflicts.own_matter(user, review):
            continue
        text_waits = vendor_reviews.text_waiting(review)
        if not text_waits:
            title = f"New photo on a review of {review.vendor.name}"
        elif vendor_reviews.is_new_business(review):
            title = f"New business and review: {review.vendor.name}"
        elif review.shown_revision_id:
            title = f"Edit of a review of {review.vendor.name}"
        else:
            title = f"New review of {review.vendor.name}"
        out.append(
            Item(
                "Review moderation",
                title,
                "Waiting for a board member's decision",
                url,
                "warning",
                # Photos are decided on the page, one by one; the list decides text.
                decision=("vendor_review", review.pk) if text_waits else (),
                seen=str(review.latest_revision_id or ""),
            )
        )
    for review in vendor_reviews.open_reports(user):
        if conflicts.own_matter(user, review):
            continue
        out.append(
            Item(
                "Review moderation",
                f"Reported review of {review.vendor.name}",
                "Still showing until the board decides to keep or hide it",
                url,
                "warning",
            )
        )
    return out


def _finance_option_items(user) -> list[Item]:
    from core import features

    out: list[Item] = []
    on = features.states()  # one query for all four
    if on.get("cashflow_forecast"):
        from ledger import cashflow

        out.extend(cashflow.my_items(user))
    if on.get("collections_legal"):
        from ledger import legal

        out.extend(legal.my_items(user))
    if on.get("capital_projects"):
        from operations import capital_projects

        out.extend(capital_projects.my_items(user))
    if on.get("insurance_claims"):
        from operations import insurance_claims

        out.extend(insurance_claims.my_items(user))
    return out


def _paper_mail_items(user) -> list[Item]:
    from comms import owner_comms, papermail, print_mail, service_send
    from governance.paper_voting import OPENED
    from ledger.models_auto import CollectionHold

    mailings = list(papermail.open_mailings())
    # A collection notice its home's hold stopped is nobody's to mail, but one the mail
    # service may still print is somebody's to cancel. Only the letters that can be one are
    # asked about.
    notices = {
        m.pk
        for m in mailings
        if m.homes_count == 1
        and (
            m.template_kind
            or ((m.shared_values or {}).get("document") or {}).get("kind") == "collection_notice"
        )
    }
    with system_access("paper mail items: any hold"):
        any_hold = bool(notices) and CollectionHold.objects.exists()
    on_hold = (
        {m.pk for m in mailings if m.pk in notices and print_mail.on_hold(m)} if any_hold else ()
    )
    # Never one's own home's: it would tell them of the hold, and they can't cancel it.
    cancel = {
        m.pk
        for m in mailings
        if m.pk in on_hold and service_send.to_check(m) and not print_mail.is_own(m, user)
    }
    mailings = [m for m in mailings if m.pk not in on_hold or m.pk in cancel]
    statements_wait = any(m.kind == "statement" for m in mailings)
    if mailings:
        held = owner_comms.held_mailing_ids()
        mailings = [m for m in mailings if m.pk not in held]
    titles = papermail.meeting_titles({m.meeting_id for m in mailings if m.meeting_id})
    out = []
    for m in mailings:
        if m.pk in cancel:
            title = f"On hold: cancel “{m.subject}” at the mail service, which may still print it"
        elif m.kind == "voting":
            n = m.homes_count
            what = m.subject.removeprefix(OPENED)
            title = f"Send the paper voting notices for “{what}” ({n} home{'s' if n != 1 else ''})"
        elif m.meeting_id and m.meeting_id in titles:
            title = f"Paper notices for {titles[m.meeting_id]} not marked as mailed"
        else:
            title = f"Paper mail “{m.subject}” not marked as mailed"
        out.append(
            Item(
                "Paper mail",
                title,
                f"{m.letters_count} letter{'s' if m.letters_count != 1 else ''} "
                f"prepared {short_date(timezone.localdate(m.created_at))}",
                reverse("paper_mail_detail", args=[m.pk]),
                "warning",
            )
        )
    # The portal should have mailed the statements by itself and stopped
    # (D-STATEMENT-AUTO): why, and where to go on.
    from comms import paper_statements, statement_autosend

    stopped = statement_autosend.trouble() if statements_wait else None
    if stopped is not None:
        out.append(
            Item(
                "Paper mail",
                f"The portal did not mail the statements for {stopped['period']['label']}",
                f"{stopped['why'][:1].upper()}{stopped['why'][1:]}. Look into it, then send them",
                stopped["url"],
                "danger",
            )
        )
    # Paper statements (0.55): this period's batch is due and not prepared.
    due = paper_statements.due_item()
    if due is not None:
        out.append(
            Item(
                "Paper mail",
                f"Prepare the paper statements for {due['label']}",
                "Owners who get no statement email get theirs by mail",
                reverse("paper_mail") + "#statements",
                "warning",
            )
        )
    out.extend(_usps_missing_items())
    out.extend(_print_mail_returned_items())
    # Official notices that bounced (D74): a paper copy is needed.
    from comms.bounces import paper_items

    out.extend(paper_items())
    return out


def _print_mail_returned_items() -> list[Item]:
    """The print-and-mail service (D155): a letter USPS returned to the
    association, until someone records that the address was checked."""
    from comms import print_mail
    from core.money import format_cents

    if not print_mail.feature_on():
        return []
    out = []
    for row in print_mail.returned_pieces():
        place = row["lot"].label if row["lot"] is not None else "a home"
        out.append(
            Item(
                "Paper mail",
                f"Letter to {place} sent through "
                f"{print_mail.provider_name(row['piece'].provider_mailing.provider)} was "
                "returned — check the address",
                "USPS returned it to the association",
                reverse("paper_mail_detail", args=[row["piece"].provider_mailing.mailing_id])
                + "#service",
                "warning",
            )
        )
    # Statements the portal held back from a batch (D-ONE-SHEET), until
    # someone records that they mailed them.
    for held in print_mail.held_statements():
        out.append(
            Item(
                "Paper mail",
                f"Statement for {held.lot.label} was held back: look at it, then mail it "
                "or mark it not needed",
                f"Not sent with the others because {held.reason}",
                reverse("paper_mail_detail", args=[held.provider_mailing.mailing_id]) + "#service",
                "warning",
            )
        )
    # Letters the service did not send (DocuPost failed, owner 2026-11-30;
    # PostGrid or Click2Mail canceled, #689), until someone records that they
    # saw it.
    for row in print_mail.failed_pieces():
        place = row["lot"].label if row["lot"] is not None else "a home"
        service = print_mail.provider_name(row["piece"].provider_mailing.provider)
        why = f"{service} did not mail it"
        if row["charged_cents"]:
            why += (
                f". {format_cents(row['charged_cents'])} for mailing it is still on the owner's "
                "account: reverse that charge if no letter goes out"
            )
        out.append(
            Item(
                "Paper mail",
                f"Letter to {place} may not have been mailed: look it up in DocuPost"
                if row["uncertain"]
                else f"Letter to {place} was not sent by {service} — print it or send it again",
                "DocuPost could not confirm it: send it again only if it isn't there"
                if row["uncertain"]
                else why,
                reverse("paper_mail_detail", args=[row["piece"].provider_mailing.mailing_id])
                + "#service",
                "warning",
            )
        )
    return out


def _mail_price_items(user) -> list[Item]:
    """PostGrid's charges no longer fit the prices (D-MAIL-PRICES): the board's."""
    from comms import mail_prices, print_mail

    if not print_mail.feature_on() or not policy.can(user, "community.manage_rules"):
        return []
    return mail_prices.my_items()


def _docupost_balance_items() -> list[Item]:
    """DocuPost's prepaid balance, as last read, below the board's threshold
    (``print_mail.docupost_low_balance_cents``)."""
    from comms import print_mail
    from core.money import format_cents

    if not print_mail.feature_on():
        return []
    balance = print_mail.balance_summary()
    if not balance or not balance["low"]:
        return []
    return [
        Item(
            "Paper mail",
            f"DocuPost balance is {format_cents(balance['cents'])} — add funds in DocuPost",
            f"Below {format_cents(balance['threshold_cents'])}; letters are refused when the "
            "price is more than the balance",
            reverse("paper_mail"),
            "warning",
        )
    ]


def _usps_missing_items() -> list[Item]:
    """USPS tracking (D60): one entry per barcoded letter with no scan 5 days
    after it was mailed, until the board marks the address checked."""
    from comms import usps_tracking

    if not usps_tracking.active():
        return []
    out = []
    for row in usps_tracking.missing_pieces():
        place = row["lot"].label if row["lot"] is not None else "a home"
        out.append(
            Item(
                "Paper mail",
                f"Paper notice to {place} has no USPS scan after 5 days — check the address",
                f"Mailed {short_date(row['mailed_on'])}",
                reverse("paper_mail_detail", args=[row["piece"].mailing_id]) + "#tracking",
                "warning",
            )
        )
    return out


def _online_payment_items(user, roles) -> list[Item]:
    """Online payment problems for the board (D32-payments): mismatches,
    returned bank payments, refunds and disputes to record, surcharges to
    refund. Reconciliation differences go to the treasurer (or the whole
    board while nobody holds that office)."""
    from payments.models import AlertKind, PaymentAlert

    alerts = list(
        PaymentAlert.objects.for_user(user).filter(resolved_at__isnull=True).select_related("lot")
    )
    if not alerts:
        return []
    treasurer = "treasurer" in roles.offices
    if not treasurer and any(a.kind == AlertKind.RECONCILIATION for a in alerts):
        from community.models import OfficeHolding
        from core.scoping import system_access

        with system_access("treasurer exists"):
            someone = OfficeHolding.objects.filter(office="treasurer").active().exists()
        treasurer = not someone
    out = []
    for a in alerts:
        if a.kind == AlertKind.RECONCILIATION and not treasurer:
            continue
        out.append(
            Item(
                "Finance overview",
                a.get_kind_display() + (f" ({a.lot.label})" if a.lot_id else ""),
                a.detail,
                reverse("online_payments"),
                "danger" if a.kind in (AlertKind.MISMATCH, AlertKind.RECONCILIATION) else "warning",
                timezone.localdate(a.created_at),
                nav="online_payments",
            )
        )
    return out


def _signin_items(user) -> list[Item]:
    """D58: make lockouts rare. Once a passkey or app is set up: a second
    strong way to sign in (two passkeys, or a passkey and the app), and new
    recovery codes when two or fewer are left."""
    from allauth.mfa.models import Authenticator

    from core import elevation

    out = []
    # D164 elevation guard: an appointed person who signs in with codes by
    # phone holds the role's powers only after a passkey or app is set up and
    # used in this session.
    from accounts import new_methods

    held = new_methods.pending_for(user)
    if held:
        out.append(
            Item(
                "Sign-in and security",
                "A new sign-in method is waiting"
                if len(held) == 1
                else f"{len(held)} new sign-in methods are waiting",
                (
                    "A passkey or app added after a code by phone works from "
                    if len(held) == 1
                    else "Passkeys or apps added after a code by phone: the first works from "
                )
                + f"{new_methods.when_words(min(h.active_from for h in held))}. If you didn't "
                f"add {'it' if len(held) == 1 else 'them'}, cancel "
                f"{'it' if len(held) == 1 else 'them'} now",
                reverse("mfa_new_method"),
                "warning",
            )
        )
    guard = elevation.waiting(user)
    if guard == "confirm":
        out.append(
            Item(
                "Sign-in and security",
                "Your new passkey or app needs a second board member",
                "Your role stays switched off until its wait is over and another board member "
                "confirms it was you",
                reverse("mfa_index"),
                "warning",
            )
        )
    elif guard:
        out.append(
            Item(
                "Sign-in and security",
                "Set up a passkey or authenticator app for your new role"
                if guard == "setup"
                else "Confirm it's you with your passkey or app to use your role",
                "Your board or staff role stays switched off until you "
                + (
                    "add a passkey or an authenticator app and sign in with it: codes by "
                    "phone are for homeowners only"
                    if guard == "setup"
                    else "confirm it's you with your passkey or authenticator app"
                ),
                reverse("mfa_index") if guard == "setup" else _confirm_url(user),
                "warning",
            )
        )
    rows = list(Authenticator.objects.filter(user=user).only("type", "data"))
    passkeys = sum(1 for a in rows if a.type == Authenticator.Type.WEBAUTHN)
    totp = any(a.type == Authenticator.Type.TOTP for a in rows)
    strong = passkeys + (1 if totp else 0)
    if strong == 0:
        # Encourage stronger sign-in (owner 2026-12-07): a homeowner signing in
        # with phone codes only, while the board has the feature on. Gone as
        # soon as a passkey or app is added; never dismissed here.
        from accounts import stronger_signin

        if stronger_signin.applies(user):
            out.append(
                Item(
                    "Sign-in and security",
                    "Add a passkey or authenticator app",
                    "Safer than a code by text: it stays on your own phone or computer. "
                    "You can keep your text codes as a backup",
                    reverse("mfa_index"),
                    "info",
                )
            )
        return out
    from accounts import reminders

    # 0.60.0: a homeowner-side login may turn this reminder off (board and
    # staff keep it; a dismissal is ignored once they hold such a role).
    # Owner 2026-12-21: homeowners are never nagged about sign-in; their backup method is
    # an optional step of Finish setting up (community.checklist) instead of a to-do.
    if (
        strong == 1
        and not reminders.may_dismiss(user)
        and not reminders.dismissed(user, reminders.BACKUP_SIGNIN)
    ):
        out.append(
            Item(
                "Sign-in and security",
                "Add a backup sign-in method",
                "A second passkey (on another phone or computer) or an authenticator app, so "
                "losing one device never locks you out",
                reverse("mfa_index"),
                "info",
            )
        )
    codes = next((a for a in rows if a.type == Authenticator.Type.RECOVERY_CODES), None)
    if codes is not None:
        left = len(codes.wrap().get_unused_codes())
        if left <= 2:
            out.append(
                Item(
                    "Sign-in and security",
                    "Make new recovery codes",
                    f"{left} recovery code{'' if left == 1 else 's'} left. New codes replace "
                    "the old ones",
                    reverse("mfa_generate_recovery_codes"),
                    "warning",
                )
            )
    return out


def _claude_items(user) -> list[Item]:
    """The person's own Claude connection in its last days (D-CONNECTOR)."""
    from accounts import connector, connector_renew

    return [
        Item(
            "Sign-in and security",
            "Renew your Claude connection",
            f"It ends {short_date(timezone.localdate(grant.expires_at))}, or sooner after "
            f"{connector.IDLE_DAYS} days without a question. Renewing takes your passkey or "
            "authenticator app; nothing changes in Claude",
            reverse("connector_page"),
            "warning",
            timezone.localdate(grant.expires_at),
            side=BOARD_SIDE,
        )
        for grant in connector_renew.ending_soon(user)
    ]


def _confirm_url(user) -> str:
    from urllib.parse import urlencode

    from core import fresh_mfa

    name = "mfa_reauthenticate_webauthn" if fresh_mfa.has_passkey(user) else "mfa_reauthenticate"
    return f"{reverse(name)}?{urlencode({'next': reverse('home')})}"


def _recovery_items(user) -> list[Item]:
    """D58: self-service account recoveries the board should know about:
    waiting ones (with Cancel on their page), and completed ones for a week."""
    from accounts import recovery_shorten
    from accounts.recovery import board_items_queryset, when
    from community.services import person_and_homes

    out = []
    for row in board_items_queryset():
        name, homes = person_and_homes(row.subject)
        who = f"{name} ({', '.join(homes)})" if homes else name
        url = reverse("recovery_board", args=[row.pk])
        if row.completed_at:
            out.append(
                Item(
                    "People",
                    f"{name} recovered their sign-in; review if unexpected",
                    f"Recovered {when(row.completed_at)} after the waiting period",
                    url,
                    "info",
                    nav="people",
                    icon="key",
                )
            )
            continue
        proposal = recovery_shorten.pending(row) if row.status == "waiting" else None
        if proposal is not None and not recovery_shorten.decide_refusal(user, proposal):
            decide = reverse("recovery_shorten_decide", args=[row.pk, proposal.pk])
            out.append(
                Item(
                    "People",
                    f"Approve or decline a shorter recovery wait for {who}",
                    "You confirmed who it is and asked to shorten the wait"
                    if proposal.proposed_by_id == user.pk
                    else "Another board member confirmed who it is and asked to shorten the wait",
                    decide,
                    "warning",
                    timezone.localdate(proposal.expires_at),
                    nav="people",
                    icon="key",
                    action_label="Review",
                    action_url=decide,
                    decision=("recovery_shorten", proposal.pk),
                )
            )
        out.append(
            Item(
                "People",
                f"Account recovery requested for {who}",
                f"Can be finished from {when(row.effective_ready_at)}"
                f"{' (wait shortened by the board)' if row.shortened else ''}. "
                "Cancel it if it looks wrong",
                url,
                "warning",
                timezone.localdate(row.effective_ready_at),
                nav="people",
                icon="key",
                action_label="Review or cancel",
                action_url=url,
            )
        )
    return out


def _contact_items(user, roles) -> list[Item]:
    """D44: "Choose how to get official notices" for an owner on the deed who
    has never answered (skipped the sign-up step, or signed up before it),
    and "Check your mailing address" for an address typed before the
    structured fields. Both from the person's own scoped profile."""
    if not roles.person_id:
        return []
    from community.models import ContactProfile
    from community.services import needs_address_check, notice_choice_due

    out = []
    profile = ContactProfile.objects.for_user(user).filter(person_id=roles.person_id).first()
    # Asked again after becoming an owner (D183, release review B7) counts too.
    unanswered = not (profile and profile.consent_changed_at and not profile.delivery_reset_at)
    if roles.owned_lot_ids and unanswered and notice_choice_due(user):
        out.append(
            Item(
                "My home",
                "Choose how to get notices, statements and letters",
                "By email or by mail: meeting, budget and other notices the association "
                "must send you",
                reverse("notice_choice"),
                "info",
                icon="paper-mail",
            )
        )
    if (
        roles.owned_lot_ids
        and (profile is None or profile.mail_to_home is None)
        and needs_address_check(roles.person_id)
    ):
        out.append(
            Item(
                "My home",
                "Check your mailing address",
                "Re-enter it in the new address fields so letters reach you",
                reverse("my_profile") + "#mailing",
                "info",
                icon="paper-mail",
            )
        )
    return out


def _balance_items(user, roles) -> list[Item]:
    """A balance due on one of my accounts, with the amount and since when.
    The date is My account's (open items: the oldest charge still open on
    the account, BUG-006) and the button's amount is what the payment page
    quotes for it (BUG-008). Only for someone who pays the account (an owner
    or household member): a view-only contact is not asked to pay
    (WD-HOME-012); the dashboard shows them the balance for information.
    Where online payment is not available the step says how to pay by check
    instead (WD-HOME-001)."""
    from community.models import Lot
    from core.money import format_cents
    from ledger.services import amount_due, owner_statement

    out = []
    payable = _payable_online(user)
    payers = payer_lot_ids(user, roles)
    for lot in Lot.objects.for_user(user).filter(pk__in=payers).order_by("number"):
        # The household's whole account (D-OWN-ERA, owner 2026-12-15).
        statement = owner_statement(lot.pk, None)
        if statement.balance <= 0:
            continue
        oldest = amount_due(lot.pk).due_on
        # A charge posted ahead of its month is due by that date, not overdue
        # since it (review BUG-005).
        upcoming = oldest is not None and oldest > timezone.localdate()
        when = f" · due {'by' if upcoming else 'since'} {short_date(oldest)}" if oldest else ""
        # 0.106.0 (owner 2026-12-13): a charge past its date is tagged Overdue; a bank
        # payment on its way that covers all of it is said, with no tag.
        from payments.bank_status import covers_balance
        from payments.bank_status import processing as bank_processing

        today = timezone.localdate()
        tone = "danger" if oldest is not None and oldest < today else "warning"
        tone = "info" if upcoming else tone
        due_on = oldest
        if covers_balance(bank_processing(user, lot.pk, None), statement.balance):
            # 0.106.0 review BUG-003: money on its way for all of it is not overdue.
            tone, when, due_on = "info", " · a bank payment for it is processing", None
        offline = {}
        if lot.pk in payable:
            label, url = _pay_shortcut(user, lot)
        else:
            offline = offline_payment(lot)
            label, url = offline["label"], offline["url"]
        out.append(
            Item(
                "My home",
                f"{format_cents(statement.balance)} due for {lot.label}",
                f"See your account and how to pay{when}",
                reverse("my_account"),
                tone,
                due_on,
                nav="my_account",
                icon="wallet",
                action_label=label,
                action_url=url,
                kind="owe",
                pay_url=_pay_panel_url(lot) if lot.pk in payable else "",
                lot_id=lot.pk,
                pay_note=offline.get("note", ""),
                slips_url=offline.get("slips_url", ""),
            )
        )
    return out


def payer_lot_ids(user, roles=None) -> frozenset[int]:
    """The account lots this person pays (owners on the deed and authorized
    contacts, ``payments.pay``), online or not: never a view-only contact's
    lot. Presentation only (who is asked to pay); paying online itself is
    checked by ``payments.checkout.require_can_pay``."""
    if not policy.can(user, "payments.pay"):
        return frozenset()
    roles = roles or policy.roles_for(user)
    return (roles.owned_lot_ids | roles.authorized_lot_ids) & roles.account_lot_ids


def offline_payment(lot) -> dict:
    """How to pay this home's balance while online payment is not available
    (off, not set up, or not for this login): by check to the mailing address
    in Community settings, with the payment slips; else ask the board. Never
    "takes about 3 minutes" (WD-HOME-001, WP-HOME-001)."""
    from community.models import CommunityProfile
    from payments.services import check_fee_words, checks_accepted

    how = reverse("my_account") + f"#how-to-pay-{lot.pk}"
    from ledger import go_live

    first = go_live.before_first_charge()
    if first is not None:
        # The portal takes no money yet: neither online nor by its slips.
        return {
            "label": "See your account",
            "url": reverse("my_account"),
            "note": f"Pay the way you do today until {first:%B} {first.day}, {first.year}: the "
            "portal takes payments from then.",
            "slips_url": "",
        }
    if not checks_accepted():
        return {
            "label": "Ask how to pay",
            "url": reverse("ask_board") + "?about=billing",
            "note": "Online payment is not available. Ask the board how to pay.",
            "slips_url": "",
        }
    profile = CommunityProfile.get()
    remit = ", ".join(line.strip() for line in profile.remit_to.splitlines() if line.strip())
    payee = profile.legal_name.strip()
    if remit:
        note = "Pay by check" + (f" to {payee}" if payee else "") + f", mailed to {remit}."
    else:
        note = "Pay by check. My account says where to send it."
    # D-FEES (Aikido PR 210): the check fee wherever owners are told to pay by check.
    note = f"{note} {check_fee_words()}".strip()
    return {
        "label": "Pay by check",
        "url": how,
        "note": note,
        "slips_url": reverse("my_payment_slips", args=[lot.pk]),
    }


def _pay_panel_url(lot) -> str:
    """My account with the Make a payment panel open on this home's one-time
    payment (WP-014): the dashboard's "Pay now"."""
    from payments import hub

    return hub.option_url(lot.pk, hub.PAY)


def _pay_shortcut(user, lot) -> tuple[str, str]:
    """The "Pay $X" button: straight to the ways to pay with every open
    charge the payer can choose, labelled with exactly what that page
    quotes. When it quotes nothing (say, only charges from before this
    person's time are open), the button opens the page to type an amount."""
    from core.money import format_cents
    from payments.checkout import PaymentError, quote_all

    url = reverse("pay_online", args=[lot.pk])
    try:
        q = quote_all(user, lot)
    except PaymentError:
        return "Pay online", url + "?choose=1"
    return f"Pay {format_cents(q.base_cents)}", url + "?all=1"


def _payable_online(user) -> frozenset[int]:
    """Lots this person can pay online now (feature on, provider set up, and
    the portal's first charge day reached: G3, #440 SIR-951)."""
    if not policy.can(user, "payments.pay"):
        return frozenset()
    from ledger import go_live

    if go_live.before_first_charge() is not None:
        return frozenset()
    from payments.checkout import payable_lot_ids
    from payments.services import online_payments_enabled

    if not online_payments_enabled():
        return frozenset()
    return payable_lot_ids(user)


def quick_actions(user) -> list[dict]:
    """Shortcuts for staff on My items and the dashboard (rendered with
    {% quick_actions %}). Each one is a link to a page that checks the same
    permission itself."""
    out = []
    if policy.can(user, "document.add"):
        out.append({"label": "Add a document", "url": reverse("add_document"), "icon": "plus"})
    if policy.can(user, "ledger.manage"):
        out.append(
            {
                "label": "Record payments received",
                "url": reverse("record_payments"),
                "icon": "receipt",
            }
        )
    return out


def counts(items: list[Item]) -> list[dict]:
    """Per-area counts (with overdue counts) for the My items page."""
    by_area: dict[str, dict] = {}
    for it in items:
        row = by_area.setdefault(it.area, {"area": it.area, "count": 0, "overdue": 0})
        row["count"] += 1
        row["overdue"] += it.overdue
    order = {a: i for i, a in enumerate(AREAS)}
    return sorted(by_area.values(), key=lambda r: order.get(r["area"], 99))


def items_for_request(request) -> list[Item]:
    """items_for(request.user), computed once per request: the sidebar counts
    and the page itself (dashboard, My items) share it.

    Not cached across requests: a count must drop the moment the step is
    taken, and the items come from many apps' records, so there is no single
    place to invalidate a longer-lived cache."""
    cached = getattr(request, "_my_items", None)
    if cached is None:
        cached = request._my_items = items_for(request.user)
    return cached


def nav_counts(user, request=None) -> dict[str, int]:
    """Items waiting on this person, by sidebar entry, plus the total
    ("my_items"). Computed once per page by core.navigation."""
    counts: dict[str, int] = {}
    items = items_for_request(request) if request is not None else items_for(user)
    # Each view counts only its own items (b067, WD-HOME-017/WD-BOARD-001):
    # in a mode, the menu (its entries, its My items badge and the phone tab
    # bar's) counts that mode's side only, the same figure as its segment of
    # the switch, its dashboard zone and My items opened from the menu.
    items = on_side(items, view_side(request) if request is not None else "")
    for it in items:
        if it.nav:
            counts[it.nav] = counts.get(it.nav, 0) + 1
    counts["my_items"] = len(items)
    # Information, not a to-do (0.60.0): the unread resolutions and policies
    # count on their menu entry only, never in My items or its total; the
    # same set as the page's Unread badges (governance.services).
    from governance.services import unread_resolution_ids

    unread = len(unread_resolution_ids(user, request))
    if unread:
        counts["resolutions"] = counts.get("resolutions", 0) + unread
    # The Inbox entry, its hub tile and the phone tab (D200, 0.90.0): the same
    # number as the page's "Needs reply" view, open owner questions and waiting
    # email conversations, each once (never part of My items or its total; the
    # My items rows filed under the Inbox still count in My items).
    from comms import inbox_list

    counts.pop("inbox", None)
    waiting = inbox_list.sidebar_count(user, request)
    if waiting:
        counts["inbox"] = waiting
    return counts


def inbox_waiting(user, request=None) -> int:
    """Email conversations in the Inbox state this person can see (each
    conversation once, D179; kept on the request). 0 without the feature,
    without ``inbox.act`` (the auditor reads but does not sort) or in
    Homeowner Mode."""
    from core import features

    cached = getattr(request, "_inbox_waiting", None) if request is not None else None
    if cached is not None:
        return cached
    # Only for those who can sort the Inbox (review F7: never the read-only auditor).
    if not policy.can(user, "inbox.act") or not features.enabled("inbox", request):
        return 0
    if request is not None and hasattr(request, "session") and view_side(request) == HOME:
        return 0
    from comms import inbox_speed, inbox_ui

    waiting = inbox_ui._waiting(user)
    # D179 (owner 2026-12-08): each conversation once, never each email.
    see = inbox_speed.may_see_claims(user)
    claims = inbox_speed.conversation_counts(waiting, user, with_claims=see)
    n = claims["total"]
    if see and request is not None:
        # 0.74.0: who has them, for the chip's words.
        request._inbox_claims = claims
    if request is not None:
        request._inbox_waiting = n
    return n


def inbox_claims_words(request) -> str:
    """The Inbox chip's extra words (0.74.0): ", 2 yours, 1 someone else's,
    4 nobody's yet"; "" when the person does not see who handles email."""
    claims = getattr(request, "_inbox_claims", None) if request is not None else None
    if not claims:
        return ""
    parts = []
    if claims["mine"]:
        parts.append(f"{claims['mine']} yours")
    if claims["others"]:
        parts.append(f"{claims['others']} handled by others")
    if claims["nobody"]:
        parts.append(f"{claims['nobody']} nobody is handling")
    return (": " + ", ".join(parts)) if parts else ""


SOON_DAYS = 2
SIDES = (HOME, BOARD_SIDE)


def view_side(request) -> str:
    """The side whose items this request's counts show: the current mode's
    ("home" or "board") for board and staff who can switch (D116), "" for
    everyone else (one list). Presentation only: never a permission."""
    from core import navigation

    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return ""
    groups = policy.roles_for(user).groups
    if not navigation.has_toggle(groups):
        return ""
    mode = navigation.current_mode(request, groups)
    return HOME if mode == navigation.HOME_MODE else BOARD_SIDE


def on_side(items: list[Item], side: str) -> list[Item]:
    """The items of one side ("home" or "board"); every item for ""."""
    if side not in SIDES:
        return list(items)
    return [i for i in items if (i.side == HOME) == (side == HOME)]


def side_stats(request) -> dict[str, dict[str, int]]:
    """Waiting items per side ("home" and "board") with how many are overdue
    or due within two days: the same My items list as the sidebar and the
    dashboard (D116), so the mode switch's notice never has its own count."""
    today = timezone.localdate()
    soon = today + datetime.timedelta(days=SOON_DAYS)
    stats = {HOME: {"n": 0, "urgent": 0, "overdue": 0, "soon": 0}}
    stats[BOARD_SIDE] = dict(stats[HOME])
    for item in items_for_request(request):
        row = stats[HOME if item.side == HOME else BOARD_SIDE]
        row["n"] += 1
        if item.overdue:
            row["overdue"] += 1
        elif item.due and item.due <= soon:
            row["soon"] += 1
    for row in stats.values():
        row["urgent"] = row["overdue"] + row["soon"]
    return stats


def _asked(name: str | None, home: str) -> str:
    """ "name, home", or the home alone (Anonymous mode, release review B6)."""
    return f"{name}, {home}" if name else home


def _teller_item(out: list, ballot, user) -> None:
    """Check paper ballots: one row while any wait for this teller."""
    from governance import amendment_paper

    if not amendment_paper.is_teller(user, ballot):
        return
    count = amendment_paper.counts(ballot)["waiting"]
    if not count:
        return
    out.append(
        Item(
            "Voting",
            f"Check paper ballots: {ballot.title}",
            f"{count} paper ballot{'s' if count != 1 else ''} to check as the independent teller",
            reverse("amendment_ballot", args=[ballot.pk]) + "#paper",
            "warning",
            None,
            nav="voting",
            icon="vote",
            side=HOME,
        )
    )
