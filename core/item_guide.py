"""How long each kind of waiting item takes and why it waits on this person
(owner, 2026-12-02: plain-language dashboards). One registry for the whole
portal: the board dashboard's "Needs you" cards ("About 2 minutes",
"Why you: ..."), the "About N minutes in all" tile, This week's estimates
and the homeowner's one "thing for you" banner all read it.

Keyed by the My items group (``Item.area``, every entry of
``core.my_items.AREAS``), by the decision kind of an item that Decisions
waiting for you records (``Item.decision[0]``, every kind registered in
``core.batch_decisions.KINDS``) and by the homeowner-side item kinds
(``Item.kind``). ``core/tests/test_item_guide.py`` fails when a group or a
decision kind is added without an entry here.

The words say why the item waits on *you* (a role or a rule), never who
else is involved: no names, homes or amounts (the item's own title and
detail carry what the person may already see).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Guide:
    minutes: int
    why: str


# By My items group (Item.area).
AREAS: dict[str, Guide] = {
    "My home": Guide(3, "it is about your own home or account."),
    "Voting": Guide(2, "a vote is open and your ballot is not in yet."),
    "Owner requests": Guide(8, "an owner is waiting for an answer from the board."),
    "Second approvals": Guide(
        3, "another board member's action is on hold until a second board member approves."
    ),
    "Board agenda": Guide(10, "the board's agenda cannot move on until this is settled."),
    "Resolutions and policies": Guide(10, "a resolution needs the board's vote, and yours counts."),
    "Invoices": Guide(4, "a bill cannot be paid until board members approve it."),
    "Homes and owners": Guide(5, "a home's record needs a board member to confirm a change."),
    "Common area bookings": Guide(3, "a neighbor is waiting to hear if their booking is approved."),
    "Architectural review": Guide(
        15, "a neighbor is waiting on a decision about their plans, and the review has a deadline."
    ),
    "Violations": Guide(10, "a notice or hearing step cannot go ahead without the board."),
    "Collections": Guide(10, "an overdue account needs the board's next step."),
    "Finance overview": Guide(10, "the association's books need a board member to finish this."),
    "Work orders": Guide(6, "a repair or job is waiting for an update."),
    "Inspections": Guide(
        15, "the Declaration requires these inspections, and a problem found waits for a fix."
    ),
    "Vendors": Guide(5, "a vendor cannot be used or paid until this is done."),
    "Renewals": Guide(5, "a contract, license or policy runs out unless it is renewed."),
    "Records requests": Guide(
        15, "the law sets a deadline for answering an owner's request to see records."
    ),
    "Resale certificates": Guide(
        20,
        "a home is being sold or refinanced and the law sets a deadline for its certificate or "
        "payoff page.",
    ),
    "Inbox": Guide(3, "you asked to be reminded about an email on this date."),
    "Records retention": Guide(5, "records are due for their kept-or-destroyed decision."),
    "Recurring deadlines": Guide(10, "a deadline the association must meet is coming up."),
    "Tasks": Guide(10, "it is assigned to you."),
    "People": Guide(5, "someone's access waits for a board member to finish it."),
    "Paper mail": Guide(5, "an official notice must still reach an owner by mail."),
    "Signatures": Guide(3, "a document waits for your signature to become the official record."),
    "Board letters": Guide(3, "a letter in the board's name waits for its next step."),
    "Review moderation": Guide(4, "a vendor review waits for the board before owners can see it."),
    "Committees": Guide(
        2, "a committee's proposed sender name waits for a board member to accept or decline it."
    ),
    "Incidents": Guide(15, "an incident with the portal is still open."),
    "Keys and connections": Guide(5, "a service connection needs a check before it works again."),
    "Security": Guide(5, "a security setting needs a board member to confirm it."),
    "System administration": Guide(5, "a server task waits for an approval."),
    "Setup": Guide(10, "something in the association's setup needs a decision."),
    "Sign-in and security": Guide(3, "it keeps your own sign-in safe."),
}

# By the decision kind (Item.decision[0]): what Decisions waiting for you
# records. A decision made there takes about two minutes.
DECISIONS: dict[str, Guide] = {
    "agenda_reply": Guide(3, "a reply to an owner's topic needs a second board member to agree."),
    "board_consent": Guide(2, "a written consent needs every board member's signature."),
    "capital_project": Guide(3, "a capital project needs the board's approval to go ahead."),
    "charge_reversal": Guide(2, "taking a charge off an account needs a second board member."),
    "delayed_agree": Guide(
        2, "a change another board member made waits for a second board member."
    ),
    "delayed_agree_sensitive": Guide(
        3, "a security change another board member made waits for a second board member."
    ),
    "disbursement": Guide(2, "a payment cannot go out until board members approve it."),
    "setup_reopen": Guide(
        2, "reopening setup mode needs a board member other than the one who asked."
    ),
    "invoice": Guide(2, "every bill needs board approval before the manager can pay it."),
    "key_change": Guide(3, "a change to a service key needs a second board member."),
    "live_minutes": Guide(5, "minutes are official once a majority of the board approves them."),
    "owner_notice": Guide(3, "nothing goes to owners until the board approves it."),
    "mfa_reset": Guide(3, "someone can't sign in until a board member decides their reset."),
    "payment_plan": Guide(2, "a payment plan needs the board's approval before it starts."),
    "presidents_letter": Guide(5, "a letter to owners waits for a board member to approve it."),
    "recovery_shorten": Guide(3, "a shorter wait for an account recovery needs a board member."),
    "reimbursement": Guide(2, "a reimbursement cannot be paid until the board approves it."),
    "resolution_consent": Guide(3, "a written consent needs every board member's signature."),
    "seat_nomination": Guide(3, "a board seat needs a second board member to confirm it."),
    "sysadmin_nomination": Guide(3, "giving system access needs a second board member."),
    "vendor_activation": Guide(2, "a vendor cannot be paid until the board approves them."),
    "vendor_review": Guide(2, "a reported vendor review waits for the board's decision."),
    "write_off": Guide(3, "a write-off needs a board member other than the one who proposed it."),
}

# By the homeowner-side item kind (Item.kind).
KINDS: dict[str, Guide] = {
    "owe": Guide(3, "it is your home's balance."),
    "ballot": Guide(2, "your ballot or answer is not in yet."),
    "ballot_group": Guide(2, "your ballot or answer is not in yet."),
    "checklist": Guide(5, "it finishes setting up your account."),
    "texts": Guide(2, "only you can choose which texts you get."),
}

DEFAULT = Guide(5, "it waits on you.")


def for_item(item) -> Guide:
    """The item's estimate and why line: its decision kind first, then its
    homeowner-side kind, then its group."""
    if item.decision and item.decision[0] in DECISIONS:
        return DECISIONS[item.decision[0]]
    if item.kind in KINDS:
        return KINDS[item.kind]
    return AREAS.get(item.area, DEFAULT)


def why_you_text(guide: Guide) -> str:
    return guide.why[:1].upper() + guide.why[1:]


def why_you(item) -> str:
    """ "Every bill needs board approval ..." (capitalised for its line)."""
    return why_you_text(for_item(item))


def minutes_words(minutes: int) -> str:
    """ "About 1 minute", "About 12 minutes", "About 1 hour 5 minutes"."""
    minutes = max(1, int(minutes))
    if minutes < 60:
        return f"About {minutes} minute{'s' if minutes != 1 else ''}"
    hours, rest = divmod(minutes, 60)
    words = f"About {hours} hour{'s' if hours != 1 else ''}"
    return words + (f" {rest} minute{'s' if rest != 1 else ''}" if rest else "")
