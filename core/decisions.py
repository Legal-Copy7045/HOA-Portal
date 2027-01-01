"""Decisions waiting for you (D134): one page for every decision that waits
on this board member, grouped by kind.

The list is My items itself: every entry tagged ``decision=(kind, id)``
(``core/batch_decisions.py`` registers each kind). So the page, its count on
the dashboard, the board agenda's button, the sidebar's My items total and
``my_items.side_stats`` all read the same list and cannot disagree.

* Batch kinds are decided with one fresh passkey or authenticator check for
  many (D124 item 12, D111 window; a sensitive kind needs the 5-minute one),
  each recorded through its own service with all its rules.
* Kinds decided one at a time (``Kind.batch`` False) keep their own button
  or page: a sign-in reset shows a one-time code to that approver, so it is
  never in a batch.
* Recused items (``recused``) are shown as "Recused" with the reason, never
  as actionable and never counted: one's own seat or sysadmin nomination,
  a reset of one's own sign-in, a key change one made, a shorter recovery
  wait in one's own household, a payment plan or reimbursement of one's own
  home, a written consent one abstains from (D65).
* Only roles ``core.policy`` allows see each kind (each source checks its
  own permission; the manager decides nothing and sees nothing here).
"""

from __future__ import annotations

from core import batch_decisions, policy

# Whoever holds one of these may open the page (all board-only today).
PERMISSIONS = (
    "agenda.decide",
    "invoice.approve",
    "seat.manage",
    "role.sysadmin.approve",
    "mfa_reset.approve",
    "system.approve_keys",
    "delayed.cancel",
    "account_recovery.shorten_approve",
    "disbursement.approve",
    "reimbursement.approve",
    "payment_plan.approve",
    "capital_project.approve",
    "resolution.record",
    "letter.approve",
    "writeoff.approve",
)

# Filters: an old list page sends its bookmarks here with its kinds chosen.
FILTERS = {
    "second": ("seat_nomination", "sysadmin_nomination", "mfa_reset"),
    "agenda": ("board_consent", "agenda_reply"),
    "keys": ("key_change",),
    "security": ("delayed_agree", "delayed_agree_sensitive"),
}
FILTER_LABELS = {
    "second": "Second approvals",
    "agenda": "Board agenda",
    "keys": "Key changes",
    "security": "Changes waiting for a second board member",
}
# The order of the groups on the page.
ORDER = (
    "board_consent",
    "resolution_consent",
    "agenda_reply",
    "owner_notice",
    "live_minutes",
    "seat_nomination",
    "sysadmin_nomination",
    "mfa_reset",
    "key_change",
    "delayed_agree",
    "delayed_agree_sensitive",
    "recovery_shorten",
    "invoice",
    "disbursement",
    "reimbursement",
    "payment_plan",
    "vendor_activation",
    "capital_project",
    "presidents_letter",
    "write_off",
)


def may_open(user) -> bool:
    return any(policy.can(user, p) for p in PERMISSIONS)


def kinds_for(filter_key: str) -> tuple[str, ...] | None:
    """The kinds a filter shows (None: everything)."""
    batch_decisions._load()
    if not filter_key:
        return None
    if filter_key in FILTERS:
        return FILTERS[filter_key]
    if filter_key in batch_decisions.KINDS:
        return (filter_key,)
    return None


def filter_label(filter_key: str) -> str:
    batch_decisions._load()
    if filter_key in FILTER_LABELS:
        return FILTER_LABELS[filter_key]
    spec = batch_decisions.KINDS.get(filter_key)
    return spec.label if spec else ""


def _order(kind: str) -> int:
    return ORDER.index(kind) if kind in ORDER else len(ORDER)


def waiting(user, *, items=None) -> list[dict]:
    """Every decision waiting on ``user`` except the agenda's written
    consents (shown with their text and tally), in page order."""
    rows = batch_decisions.waiting(user, items=items)
    _name_resets(rows, user)
    return sorted(rows, key=lambda r: _order(r["kind"]))


def _name_resets(rows, viewer) -> None:
    """Whose sign-in a reset removes (name, email, current homes), who
    started it and how the identity was checked, so the approving board
    member knows exactly whose authenticators go (UX review)."""
    ids = [r["target_id"] for r in rows if r["kind"] == "mfa_reset"]
    if not ids:
        return
    from accounts.models import MfaReset
    from community.models import Ownership
    from core.people import audit_name, display_name
    from core.scoping import system_access

    with system_access("decisions: sign-in resets"):
        resets = {
            r.pk: r
            for r in MfaReset.objects.filter(pk__in=ids).select_related("subject", "started_by")
        }
    lots: dict[int, list[str]] = {}
    for o in (
        Ownership.objects.for_user(viewer)
        .active()
        .filter(person__user_id__in={r.subject_id for r in resets.values()})
        .select_related("lot", "person")
        .order_by("lot__number")
    ):
        lots.setdefault(o.person.user_id, []).append(o.lot.label)
    for row in rows:
        reset = resets.get(row["target_id"]) if row["kind"] == "mfa_reset" else None
        if reset is None:
            continue
        homes = "; ".join(lots.get(reset.subject_id, [])) or "no current home"
        row["title"] = f"Sign-in reset for {display_name(reset.subject)}"
        row["detail"] = (
            f"{reset.subject.email} · {homes} · Started by {audit_name(reset.started_by)} on "
            f"{reset.started_at:%b %-d} · identity checked: "
            f"{reset.get_verification_method_display().lower()}"
        )


def count(user, *, items=None) -> int:
    return batch_decisions.waiting_count(user, items=items)


def _recused(kind: str, target_id: int, title: str, reason: str, url: str = "") -> dict:
    batch_decisions._load()
    spec = batch_decisions.KINDS[kind]
    return {
        "kind": kind,
        "target_id": target_id,
        "key": f"{kind}_{target_id}",
        "title": title,
        "label": spec.label,
        "reason": reason,
        "url": url,
    }


def recused(user) -> list[dict]:
    """Decisions this person may not take because the matter is their own:
    listed as "Recused", never actionable and never counted (D65)."""
    from django.urls import reverse

    from core import conflicts
    from core.scoping import system_access

    can = policy.can
    out: list[dict] = []
    if can(user, "seat.manage"):
        from community.models import BoardSeatNomination

        with system_access("decisions: own seat proposals"):
            rows = list(
                BoardSeatNomination.objects.filter(outcome="", person__user_id=user.pk)
                .exclude(nominated_by=user)
                .select_related("person")
            )
        for n in rows:
            out.append(
                _recused(
                    "seat_nomination",
                    n.pk,
                    f"Proposed board seat: {n.person.display_name}",
                    "This proposal is about you: another board member decides it.",
                )
            )
    if can(user, "role.sysadmin.approve"):
        from community.models import SysadminNomination

        with system_access("decisions: own sysadmin nominations"):
            rows = list(
                SysadminNomination.objects.filter(person__user_id=user.pk)
                .exclude(nominated_by=user)
                .select_related("person")
            )
        for n in rows:
            if n.is_open:
                out.append(
                    _recused(
                        "sysadmin_nomination",
                        n.pk,
                        f"Sysadmin nomination: {n.person.display_name}",
                        "This nomination is about you: another board member decides it.",
                    )
                )
    if can(user, "mfa_reset.approve"):
        from accounts.mfa_reset import household_bars
        from accounts.models import MfaReset

        with system_access("decisions: own sign-in resets"):
            rows = [
                r
                for r in MfaReset.objects.exclude(started_by=user).select_related("subject")
                if r.status == "awaiting_approval"
            ]
        for r in rows:
            if r.subject_id == user.pk:
                title = "Sign-in reset of your own account"
                why = "This reset is of your own sign-in: another board member decides it."
            elif household_bars(user, r.subject, page=True):
                title = "Sign-in reset in your own household"
                why = (
                    "This reset is for someone in your household: another board member decides it."
                )
            else:
                continue
            out.append(_recused("mfa_reset", r.pk, title, why))
    if can(user, "system.approve_keys"):
        from core import credentials

        for cs in credentials.state().changes:
            c = cs.change
            if cs.state == credentials.PENDING and conflicts.own_matter(user, c):
                svc = credentials.BY_KEY.get(c.service)
                out.append(
                    _recused(
                        "key_change",
                        c.pk,
                        f"Key change: {svc.label if svc else c.service}",
                        "You made this change: another board member confirms it.",
                        reverse("keys_change", args=[c.pk]),
                    )
                )
    if can(user, "account_recovery.shorten_approve"):
        from accounts import recovery_shorten
        from accounts.recovery import board_items_queryset

        for row in board_items_queryset():
            if row.completed_at or row.status != "waiting":
                continue
            proposal = recovery_shorten.pending(row)
            if proposal is None or proposal.proposed_by_id == user.pk:
                continue
            if recovery_shorten._own(user, row):
                out.append(
                    _recused(
                        "recovery_shorten",
                        proposal.pk,
                        "A shorter account recovery wait",
                        conflicts.note_for(row, user),
                    )
                )
    if can(user, "payment_plan.approve"):
        from core import features

        if features.enabled("payment_plans"):
            from ledger import payment_plans
            from ledger.models_finance_gaps import PaymentPlan

            with system_access("decisions: own payment plans"):
                plans = list(PaymentPlan.objects.select_related("lot"))
            for plan in plans:
                if payment_plans.status(plan) == "proposed" and conflicts.own_matter(user, plan):
                    out.append(
                        _recused(
                            "payment_plan",
                            plan.pk,
                            f"Approve the payment plan for {plan.lot.label}",
                            conflicts.note_for(plan, user),
                        )
                    )
    if can(user, "reimbursement.approve"):
        from core import features

        if features.enabled("reimbursements"):
            from operations import reimbursements
            from operations.models import ReimbursementClaim

            with system_access("decisions: own reimbursements"):
                claims = list(ReimbursementClaim.objects.all()[:200])
            seen = set()
            for claim in claims:
                if claim.request_id in seen:
                    continue  # one line for a request with several items
                own = reimbursements.own_claim(user, claim)
                if not own and not reimbursements.is_co_owner(user, claim):
                    continue
                if reimbursements.state(claim)["status"] == "awaiting" and (
                    own or reimbursements.co_owner_waits(user, claim)
                ):
                    out.append(
                        _recused(
                            "reimbursement",
                            claim.pk,
                            "Approve a reimbursement",
                            reimbursements.own_claim_words(user)
                            if own
                            else reimbursements.CO_OWNER_WORDS,
                        )
                    )
                    if claim.request_id:
                        seen.add(claim.request_id)
    if can(user, "agenda.decide"):
        from django.utils import timezone

        from governance import agenda
        from governance.models import BoardDecision, DecisionPath

        me = agenda._person(user)
        if me is not None:
            for d in BoardDecision.objects.filter(
                path=DecisionPath.CONSENT, result__isnull=True, closes_at__gt=timezone.now()
            ).select_related("item"):
                if me.pk not in agenda.asked(d) and agenda._is_own(me, d.item):
                    out.append(
                        _recused(
                            "board_consent",
                            d.pk,
                            d.item.title,
                            "Your own home or matter: you abstain and are left out of the count.",
                            reverse("agenda_item", args=[d.item_id]),
                        )
                    )
    return sorted(out, key=lambda r: _order(r["kind"]))


def own_proposals(user) -> list[dict]:
    """What this person proposed that waits for another board member, with
    its withdraw or cancel button (the old Second approvals page had them)."""
    from django.urls import reverse

    from accounts.mfa_reset import CONTACT_RULE, changed_contact_recently, household_bars
    from accounts.mfa_reset import RULE as RESET_RULE
    from community.services import SEAT_RULE, SYSADMIN_RULE
    from core import approval_rules, delayed
    from core.scoping import system_access

    can = policy.can
    out: list[dict] = []

    def finish(key, starter_at, name, pk):
        """The button to finish it alone, where the approval rule lets them
        (the check is asked on the click, D-CHECK-ASKED)."""
        if not approval_rules.starter_could_finish(key, user, started_at=starter_at):
            return {}
        return {"finish_url": reverse(name, args=[pk, "approve"]), "finish": "Approve"}

    if can(user, "seat.manage"):
        from community.models import BoardSeatNomination

        with system_access("decisions: my seat proposals"):
            rows = list(
                BoardSeatNomination.objects.filter(outcome="", nominated_by=user).select_related(
                    "person"
                )
            )
        for n in rows:
            out.append(
                {
                    "title": f"Proposed board seat: {n.person.display_name}",
                    "url": reverse("seat_nomination_decide", args=[n.pk, "decline"]),
                    "button": "Withdraw",
                    "confirm": "Withdraw this board seat proposal?",
                    **finish(SEAT_RULE, n.nominated_at, "seat_nomination_decide", n.pk),
                }
            )
    if can(user, "role.sysadmin.approve"):
        from community.models import SysadminNomination

        with system_access("decisions: my sysadmin nominations"):
            rows = list(
                SysadminNomination.objects.filter(nominated_by=user).select_related("person")
            )
        for n in rows:
            if n.is_open:
                out.append(
                    {
                        "title": f"Sysadmin nomination: {n.person.display_name}",
                        "url": reverse("nomination_decide", args=[n.pk, "decline"]),
                        "button": "Withdraw",
                        "confirm": "Withdraw this sysadmin nomination?",
                        **finish(SYSADMIN_RULE, n.nominated_at, "nomination_decide", n.pk),
                    }
                )
    if can(user, "mfa_reset.approve"):
        from accounts.models import MfaReset

        with system_access("decisions: my sign-in resets"):
            rows = [
                r
                for r in MfaReset.objects.filter(started_by=user).select_related("subject")
                if r.status == "awaiting_approval"
            ]
        from core.people import display_name

        for r in rows:
            out.append(
                {
                    "title": f"Sign-in reset for {display_name(r.subject)}",
                    "url": reverse("reset_decide", args=[r.pk, "cancel"]),
                    "button": "Cancel",
                    "confirm": "Cancel this sign-in reset? Nothing is changed.",
                    **(
                        {}
                        if household_bars(user, r.subject, page=True)
                        else finish(RESET_RULE, r.started_at, "reset_decide", r.pk)
                        if not changed_contact_recently(user, r.subject)
                        or finish(CONTACT_RULE, r.started_at, "reset_decide", r.pk)
                        else {}
                    ),
                }
            )
    if can(user, "delayed.cancel"):
        for action in delayed.open_actions():
            if (
                action.proposed_by_id == user.pk
                and delayed.state(action).state == delayed.WAITING_AGREEMENT
                and delayed.may_agree(action, user)
            ):
                out.append(
                    {
                        "title": action.summary,
                        "url": reverse("delayed_action", args=[action.pk, "cancel"]),
                        "button": "Cancel",
                        "confirm": "Cancel this? Nothing is changed.",
                        "finish_url": reverse("delayed_action", args=[action.pk, "agree"]),
                        "finish": "Agree",
                    }
                )
    return out
