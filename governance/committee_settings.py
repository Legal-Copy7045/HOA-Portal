"""A committee's settings (owner 2026-12-04, 0.72.0): its kind (a social
committee runs its own events), the sender name on its emails, and the
budget line its spending is shown against.

* The board sets them (``committee.manage``); a committee member may only
  propose a sender name, which the board accepts or declines (never the
  proposer). Every change is audited with ids and field names only.
* Sender name rules (decision 5): one line, 3 to 60 characters of letters,
  digits, spaces and ``& ' . , - ( )``; never "Board" or "Manager" in any
  case, also after look-alike characters are folded (Cyrillic or Greek
  letters, digits for letters, accents); and never the association's or the
  board's own sender name. The sending address never changes, so SPF, DKIM
  and DMARC keep passing: only the display name differs.
* Spending (decisions 3 and 4): a read-only view of the committee's budget
  line for the current fiscal year (budgeted, approved or paid, waiting for
  the board). A committee approves no spending: every contract or purchase
  goes to the board through the existing paths (expense claims, invoices).
"""

from __future__ import annotations

import re
import unicodedata
from email.utils import formataddr, parseaddr

from django.db import IntegrityError, transaction
from django.utils import timezone

from audit.services import record_event
from core import policy
from core.policy import SYSTEM, require
from core.text import single_line
from governance.models import (
    SENDER_NAME_MAX,
    Committee,
    CommitteeKind,
    CommitteeSenderProposal,
)
from governance.services import GovernanceError, is_committee_member

SENDER_NAME_MIN = 3
_ALLOWED = re.compile(r"^[\w &'.,()\-]+$")
FORBIDDEN_WORDS = ("board", "manager")

# Look-alike characters folded before the forbidden-word check (decision 5):
# Cyrillic and Greek letters that look Latin, and digits and signs used for
# letters. Applied before and after case folding.
_LOOKALIKE_FROM = (
    "\u0430\u0410\u0432\u0412\u0435\u0415\u0451\u043a\u041a\u043c\u041c\u043d"
    "\u041d\u043e\u041e\u0440\u0420\u0441\u0421\u0442\u0422\u0443\u0423\u0445"
    "\u0425\u0456\u0406\u0458\u0408\u0501\u051b\u0455\u0405\u0261\u0578\u057d"
    "\u04bb\u04cf\u04c0\u044c\u042c\u03b1\u0391\u03b2\u0392\u03b5\u0395\u03b7"
    "\u0397\u03b9\u0399\u03ba\u039a\u03bc\u039c\u03bd\u039d\u03bf\u039f\u03c1"
    "\u03a1\u03c4\u03a4\u03c5\u03c7\u03a7\u03f2\u051d0134"
    "56789@$|!\u20ac\u00df"
)
_LOOKALIKE_TO = (
    "aabbeeekkmmhhooppccttyyxxiijjdqssgnuhllbbaabbeenhiikkmmvnooppttuxxcwoleasgtbgaslieb"
)
_CONFUSABLES = str.maketrans(_LOOKALIKE_FROM, _LOOKALIKE_TO)

SENDER_RULE = "committee.sender_name"  # its approval rule (D181, core.approval_rules)


def skeleton(text: str) -> str:
    """``text`` folded for comparison: compatibility forms, accents and
    look-alike characters folded, case folded, only a-z kept ("B0\u00e4rd" and
    "Board" spelled with Cyrillic letters both become "board")."""
    text = unicodedata.normalize("NFKC", text or "").translate(_CONFUSABLES)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.casefold().translate(_CONFUSABLES)
    return re.sub(r"[^a-z]", "", text)


def _latin_only(name: str) -> bool:
    """Every character is plain ASCII once accents are taken off (and
    compatibility forms, such as full-width letters, folded)."""
    text = unicodedata.normalize("NFKD", name)
    return "".join(c for c in text if not unicodedata.combining(c)).isascii()


def _contains_forbidden(name: str) -> str:
    base = skeleton(name)
    # "rn" reads as "m" ("Rnanager"), "vv" as "w".
    variants = {base, base.replace("rn", "m"), base.replace("vv", "w")}
    for word in FORBIDDEN_WORDS:
        if any(word in v for v in variants):
            return word
    return ""


def association_sender_names() -> set[str]:
    """The names the association and the board already send or sign as:
    the display name of the association's sender, the site and legal
    names, and the board's reply name ("The board" or the management
    company)."""
    from django.conf import settings

    from comms.inbox import board_name
    from community.models import CommunityProfile
    from core.email import default_from
    from core.site_name import short_name

    names = {settings.SITE_NAME, short_name(), board_name(), "The board", "Board"}
    display, _addr = parseaddr(default_from() or "")
    names.add(display)
    profile = CommunityProfile.get()
    names.add(profile.legal_name or "")
    names.add(getattr(profile, "management_company_name", "") or "")
    return {n for n in names if n and n.strip()}


def check_sender_name(name: str) -> str:
    """The cleaned name, or GovernanceError saying which rule it breaks.
    Blank is allowed (the association's own sender is used)."""
    name = single_line(name or "")
    if not name:
        return ""
    if len(name) > SENDER_NAME_MAX:
        raise GovernanceError(f"Keep the sender name to {SENDER_NAME_MAX} characters or fewer.")
    if len(name) < SENDER_NAME_MIN:
        raise GovernanceError(f"The sender name needs at least {SENDER_NAME_MIN} characters.")
    if not _ALLOWED.match(name) or "_" in name:
        raise GovernanceError(
            "Use letters, numbers, spaces and & ' . , - ( ) only in the sender name."
        )
    if not skeleton(name):
        raise GovernanceError("The sender name needs some letters.")
    word = _contains_forbidden(name)
    if word:
        raise GovernanceError(
            f'A committee\'s sender name may not contain "{word.capitalize()}": '
            "owners must never mistake committee email for the board's or the manager's."
        )
    if not _latin_only(name):
        # Letters of other scripts (Coptic, Cherokee, small capitals, ...)
        # can read as Latin ones the folding table does not know, so they
        # could spell "Board" or "Manager" unseen (review CI-014).
        raise GovernanceError(
            "Use Latin letters (accents are fine), numbers, spaces and & ' . , - ( ) only "
            "in the sender name."
        )
    mine = skeleton(name)
    for other in association_sender_names():
        if skeleton(other) and skeleton(other) == mine:
            raise GovernanceError(
                "The sender name must differ from the association's and the board's own."
            )
    return name


def from_address(committee) -> str | None:
    """The From header for the committee's emails: its sender name with the
    association's own sending address (unchanged, so SPF, DKIM and DMARC
    still pass), or None to use the association's sender as it is."""
    from core.email import default_from

    if not committee.sender_name:
        return None
    _display, address = parseaddr(default_from() or "")
    if not address:
        return None
    try:
        name = check_sender_name(committee.sender_name)
    except GovernanceError:
        return None  # a name the rules no longer allow is never used
    return formataddr((name, address)) if name else None


# --- The board sets; a member proposes ------------------------------------------------------


def update_settings(
    committee: Committee,
    *,
    kind: str | None = None,
    sender_name: str | None = None,
    budget_category=None,
    set_budget_category: bool = False,
    actor,
    request=None,
) -> Committee:
    """The board changes a committee's kind, sender name or budget line.
    Audited as ``committee.settings_changed`` with the field names only."""
    require(actor, "committee.manage")
    changed: list[str] = []
    with transaction.atomic():
        row = Committee.objects.select_for_update().get(pk=committee.pk)
        if kind is not None and kind != row.kind:
            if kind not in CommitteeKind.values:
                raise GovernanceError("Choose a kind of committee.")
            row.kind = kind
            changed.append("kind")
        if sender_name is not None:
            cleaned = check_sender_name(sender_name)
            if cleaned != row.sender_name:
                row.sender_name = cleaned
                changed.append("sender_name")
        if set_budget_category:
            new_id = budget_category.pk if budget_category is not None else None
            if budget_category is not None and not budget_category.active:
                raise GovernanceError("Choose an expense category that is in use.")
            if new_id != row.budget_category_id:
                row.budget_category_id = new_id
                changed.append("budget_category")
        if changed:
            row.save(update_fields=changed)
            record_event(
                "committee.settings_changed",
                actor=actor,
                request=request,
                target=row,
                metadata={"fields": " ".join(changed), "kind": row.kind},
            )
    committee.kind = row.kind
    committee.sender_name = row.sender_name
    committee.budget_category_id = row.budget_category_id
    return committee


def can_propose(user, committee) -> bool:
    return bool(
        committee.active
        and policy.can(user, "committee.sender_propose")
        and is_committee_member(user, committee)
        and user is not SYSTEM
    )


def waiting_proposal(committee) -> CommitteeSenderProposal | None:
    return CommitteeSenderProposal.objects.filter(
        committee=committee, decided_at__isnull=True
    ).first()


def propose_sender_name(committee: Committee, *, name: str, actor, request=None):
    """A member of this committee proposes a sender name for the board."""
    if not can_propose(actor, committee):
        from django.core.exceptions import PermissionDenied

        raise PermissionDenied("committee")
    from community.services import _refuse_read_only

    _refuse_read_only(actor)
    cleaned = check_sender_name(name)
    if not cleaned:
        raise GovernanceError("Write the sender name you propose.")
    try:
        with transaction.atomic():
            proposal = CommitteeSenderProposal.objects.create(
                committee=committee, name=cleaned, proposed_by=actor
            )
    except IntegrityError as exc:
        raise GovernanceError(
            "A proposal is already waiting for the board; it decides that one first."
        ) from exc
    record_event(
        "committee.sender_name_proposed",
        actor=actor,
        request=request,
        target=committee,
        metadata={"proposal_id": proposal.pk},
    )
    return proposal


def decide_sender_proposal(
    proposal: CommitteeSenderProposal, *, accept: bool, actor, request=None
) -> CommitteeSenderProposal:
    """The board accepts (the name becomes the committee's) or declines. The
    proposer never decides their own proposal."""
    from core import approval_rules

    require(actor, "committee.manage")
    approval_rules.require_fresh(SENDER_RULE, request, error=GovernanceError)
    alone = ""
    if actor is not SYSTEM and proposal.proposed_by_id == actor.pk:
        # Its approval rule (D181): by default a board member who did not propose it.
        alone = approval_rules.alone(SENDER_RULE, actor, request, started_at=proposal.proposed_at)
        if not alone:
            raise GovernanceError(
                approval_rules.refusal(
                    SENDER_RULE, "Another board member decides a proposal you made."
                )
            )
    with transaction.atomic():
        row = CommitteeSenderProposal.objects.select_for_update().get(pk=proposal.pk)
        if alone:
            approval_rules.record_alone(
                SENDER_RULE, actor, request, "committee.sender_name", row, basis=alone
            )
        if row.decided_at is not None:
            raise GovernanceError("This proposal was already decided.")
        committee = Committee.objects.get(pk=row.committee_id)
        if accept:
            update_settings(committee, sender_name=row.name, actor=actor, request=request)
        row.decided_by = None if actor is SYSTEM else actor
        row.decided_at = timezone.now()
        row.accepted = bool(accept)
        row.save(update_fields=["decided_by", "decided_at", "accepted"])
        record_event(
            "committee.sender_name_decided",
            actor=actor,
            request=request,
            target=committee,
            metadata={"proposal_id": row.pk, "accepted": bool(accept)},
        )
    return row


# --- Spending: a view only (decisions 3 and 4) ------------------------------------------------


def can_view_spending(user, committee) -> bool:
    if not policy.can(user, "committee.spending_view"):
        return False
    if policy.can(user, "committee.view_all"):
        return True
    return is_committee_member(user, committee)


def spending(committee: Committee, *, actor, today=None) -> dict:
    """The committee's budget line this fiscal year: budgeted (the adopted
    or draft budget's lines in its category), approved or paid invoices,
    and invoices still waiting for the board, as totals in cents with
    counts. Totals only: no vendor, home or person."""
    from django.core.exceptions import PermissionDenied

    if not can_view_spending(actor, committee):
        raise PermissionDenied("committee")
    from ledger.books.periods import fiscal_year_of
    from ledger.disbursements import fiscal_year_range
    from ledger.models import Budget, BudgetLine
    from operations.models import Invoice

    today = today or timezone.localdate()
    year = fiscal_year_of(today)
    start, end = fiscal_year_range(year)
    out = {
        "fiscal_year": year,
        "category": committee.budget_category,
        "budget_cents": None,
        "budget_status": "",
        "spent_cents": 0,
        "spent_count": 0,
        "waiting_cents": 0,
        "waiting_count": 0,
        "left_cents": None,
    }
    if committee.budget_category_id is None:
        return out
    budget = Budget.objects.filter(fiscal_year=year).first()
    if budget is not None:
        lines = BudgetLine.objects.filter(
            budget=budget, kind="expense", category_id=committee.budget_category_id
        )
        if lines.exists():
            out["budget_cents"] = sum(line.annual_cents for line in lines)
            out["budget_status"] = budget.get_status_display()
    invoices = Invoice.objects.filter(
        category_id=committee.budget_category_id,
        invoice_date__gte=start,
        invoice_date__lt=end,
    )
    for state, cents in invoices.values_list("state", "amount_cents"):
        if state in ("approved", "paid"):
            out["spent_cents"] += cents
            out["spent_count"] += 1
        elif state == "pending_approval":
            out["waiting_cents"] += cents
            out["waiting_count"] += 1
    if out["budget_cents"] is not None:
        out["left_cents"] = out["budget_cents"] - out["spent_cents"]
    return out
