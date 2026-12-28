"""The collection policy as a timeline for each home (0.55.0).

The board records its adopted collection policy as rules with citations
(community/rules.py, group "Collection policy"): the days past due at which a
reminder email, the first notice, the second notice, the final notice (intent
to lien) and a referral to counsel come due, and the smallest past-due amount
the policy acts on. From them and each home's records this module works out
the home's case status and its NEXT STEP with the date it is due:

- days past due count from the oldest charge still open on today's owners'
  account (the same open-item figures as every notice, D33-acctfix-4);
- a letter step is never due sooner than the notice period after the letter
  before it (``collections.notice_days``, the letters' own rule);
- a home on a payment plan in good standing is paused; a referred case is
  with counsel (the legal panel takes over); a closed case with the account
  still behind starts again with a new case.

Nothing here sends, charges or files anything by itself. Each step is one click by
a person (``take_step``), or up to the second notice the portal's own once the board
turned that on (``ledger.collection_auto``): the reminder email (unless the courtesy email day
already sends it automatically), a notice letter through the existing letter
sequence with its paper-mail copy, and, for referral, the board's decision on
the case page. Collection costs are never charged from here.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from community.models import Lot
from community.rules import rule, rule_with_citation
from core.money import format_cents
from core.policy import SYSTEM, can, require
from core.scoping import system_access
from ledger.accounts import CURRENT
from ledger.models import CollectionCase, CollectionLetter, CourtesyReminder, LetterKind

REMINDER, FIRST, SECOND, FINAL, REFER = "reminder", "first", "second", "final", "refer"
STEP_RULES = {
    REMINDER: "collections.reminder_days",
    FIRST: "collections.first_notice_days",
    SECOND: "collections.second_notice_days",
    FINAL: "collections.final_notice_days",
    REFER: "collections.refer_days",
}
STEP_LABELS = {
    REMINDER: "Send the reminder email",
    FIRST: "Send the first notice",
    SECOND: "Send the second notice",
    FINAL: "Send the final notice",
    REFER: "Board: refer to counsel or agree a payment plan",
}
LETTER_OF = {FIRST: LetterKind.FIRST, SECOND: LetterKind.SECOND, FINAL: LetterKind.FINAL}
MIN_RULE = "collections.min_balance_cents"


class CollectionPolicyError(ValueError):
    """A refusal the page shows."""


class MailNotTaken(CollectionPolicyError):
    """The mail service took none of the reminder's emails: try again later."""


def active() -> bool:
    """The board has recorded a policy (the first notice's days)."""
    return rule(STEP_RULES[FIRST]) is not None


def steps() -> list[dict]:
    """The policy's steps in order, each with its days (None: the notice
    period after the step before) and the rule's citation."""
    out = []
    for key, rule_key in STEP_RULES.items():
        days, citation = rule_with_citation(rule_key)
        if key == REMINDER and days is None:
            continue  # no reminder step in this policy
        out.append({"key": key, "days": days, "citation": citation, "label": STEP_LABELS[key]})
    return out


@dataclass
class Timeline:
    lot: Lot
    past_due_cents: int
    since: datetime.date | None  # the oldest open charge's due date
    days_past_due: int
    case: CollectionCase | None
    status: str  # what people read in the Case column
    next_key: str = ""  # REMINDER / FIRST / SECOND / FINAL / REFER, "" for none
    next_label: str = ""
    due_on: datetime.date | None = None
    paused: bool = False
    # D169: the stage carried over from the previous manager, if it holds.
    carried: object = None
    with_attorney: bool = False
    hold: object = None  # the hold in force (ledger/collection_holds.py)
    # Set when the notices' days start later than the oldest charge (go-live grace period).
    counted_from: datetime.date | None = None

    @property
    def counted_words(self) -> str:
        if self.counted_from is None:
            return ""
        day = self.counted_from
        return f"counted from {day:%B} {day.day}, {day.year}, when the go-live period ended"

    @property
    def due(self) -> bool:
        return bool(self.next_key and self.due_on and self.due_on <= timezone.localdate())


def _past_due(lot_id: int, today: datetime.date) -> tuple[int, datetime.date | None, list]:
    """What is past due, since when, and each such charge (posted on, cents), leaving
    out the opening balances the go-live grace period holds (ledger/go_live.py)."""
    from ledger import allocation, go_live
    from payments import autopay

    charges, _credit = allocation.open_items_as_of(lot_id, today, account=CURRENT)
    held_before = go_live.held_before(today)
    late = [
        (on, cents)
        for on, cents in charges
        if cents > 0 and on < today and (held_before is None or on >= held_before)
    ]
    # What a raise left and the yearly automatic payment takes: its owner may leave it for that.
    if late and (waiting := autopay.yearly_collects(lot_id)):
        late = [
            (on, cents)
            for pk, (cents, on) in _late_charges(lot_id, today).items()
            if pk not in waiting
        ]
    if not late:
        return 0, None, []
    return sum(c for _on, c in late), min(on for on, _c in late), late


def _letters(case) -> dict[str, datetime.date]:
    if case is None:
        return {}
    return dict(
        CollectionLetter.objects.unscoped("collection timeline")
        .filter(case=case)
        .values_list("kind", "generated_on")
    )


def _reminded(lot_id: int, since: datetime.date) -> bool:
    return (
        CourtesyReminder.objects.unscoped("collection timeline")
        .filter(lot_id=lot_id, sent_at__date__gte=since)
        .exists()
    )


def _reminder_recipients(lot: Lot) -> tuple[set[str], set[str]]:
    """(owners with an active login, owners without one who chose email and have an
    address on file): a login is the owner's choice (D-NOLOGIN, #653). Owners on paper
    read the past due amount on their statement."""
    from community.models import ContactProfile, Ownership
    from community.services import email_on_file
    from payments.pay_codes import signed_up

    logins, others = set(), set()
    with system_access("reminder recipients"):
        people = [
            o.person
            for o in Ownership.objects.active().filter(lot=lot).select_related("person__user")
        ]
        chose = set(
            ContactProfile.objects.filter(
                person__in=people, electronic_notice_consent=True
            ).values_list("person_id", flat=True)
        )
        # A login with no way in yet reads what somebody without one reads, as on the
        # statement email (#411 SIR-503).
        signs_in = signed_up([p.user_id for p in people if p.user_id])
    for person in people:
        if person.user_id:
            if person.user.is_active and person.user.email:
                (logins if person.user_id in signs_in else others).add(person.user.email)
        elif person.pk in chose and (email := email_on_file(person)):
            others.add(email)
    return logins, others - logins


def reminder_emails(lot: Lot) -> list[str]:
    """Where the reminder email goes."""
    logins, others = _reminder_recipients(lot)
    return sorted(logins | others)


def _late_charges(lot_id: int, today: datetime.date) -> dict[int, tuple[int, datetime.date]]:
    """{entry id: (open cents, posted on)} of what is past due and not held at go-live."""
    from ledger import allocation, go_live

    held = go_live.held_before(today)
    state = allocation.state_as_of(lot_id, today, account=CURRENT)
    return {
        pk: (cents, state.entries[pk].posted_on)
        for pk, cents in state.open.items()
        if cents > 0
        and state.entries[pk].posted_on < today
        and (held is None or state.entries[pk].posted_on >= held)
    }


def _to_ask_for(
    lot_id: int, today: datetime.date
) -> tuple[dict[int, tuple[int, datetime.date]], int]:
    """(``_late_charges`` without what an agreed payment plan and the yearly automatic
    payment take, what stays of them after bank payments on their way and what an automatic
    payment is about to pay)."""
    from ledger import go_live, payment_plans, plan_money, services
    from ledger.accounts import current_account_id
    from payments import autopay, bank_status

    account = current_account_id(lot_id)
    late = _late_charges(lot_id, today)
    plan = payment_plans.kept_plan(lot_id, account, today) if late else None
    # Never more than the account owes: credit kept for an approved refund leaves charges
    # open that the balance doesn't show (D-REFUND-HOLD).
    most = services.balance(lot_id, account=account)
    sent = max(bank_status.all_processing_cents(lot_id), 0)
    if plan is not None:
        # A month whose money went to the plan's older charges was paid (D-PLAN-KEPT).
        stands = plan_money.standing(
            plan, today, coming=sent, coming_for=bank_status.all_on_the_way(lot_id)
        )
        held = go_live.held_before(today)
        late = {
            pk: (cents, stands.days[pk])
            for pk, cents in stands.others.items()
            if stands.days[pk] < today and (held is None or stands.days[pk] >= held)
        }
    if late:  # the yearly automatic payment takes these (#674)
        for pk in autopay.yearly_collects(lot_id):
            late.pop(pk, None)
    open_cents = {pk: cents for pk, (cents, _posted_on) in late.items()}
    owed = sum(open_cents.values())
    if plan is None:
        owed -= _on_the_way(lot_id, open_cents)
    owed = min(owed, most - sent)
    if owed <= 0:
        return late, 0
    coming = autopay.retry_pays(lot_id, open_cents) + autopay.posted_late_pays(lot_id, open_cents)
    return late, max(owed - coming, 0)


def reminder_asks(lot_id: int, today: datetime.date) -> int:
    """What the month's friendly reminder asks this home for: what is past due and not
    held at go-live, less an agreed payment plan's charges, bank payments on their way and
    what an automatic payment is about to pay (a failed one's second try, a month posted
    late). When one of those fails, the next day's run asks for it. 0 once a formal notice
    went out for debt that is still open."""
    from ledger import carried_stage

    late, owed = _to_ask_for(lot_id, today)  # first: a plan has a case, often with a notice
    if not late:
        return 0
    with system_access("reminder: notices sent"):
        case = CollectionCase.objects.filter(lot_id=lot_id).exclude(state="closed").first()
    letters = dict(carried_stage.letters_sent(carried_stage.applying(lot_id, today)))
    if case is not None and not is_sellers_case(case):
        letters |= _letters(case)
    if letters:
        last = max(letters.values())
        if any(posted_on <= last for _cents, posted_on in late.values()):
            return 0
    return owed


def _on_the_way(lot_id: int, charges) -> int:
    """What bank payments on their way will pay of ``charges`` (entry ids)."""
    from ledger import allocation
    from payments import bank_status

    pending = bank_status.all_on_the_way(lot_id)
    if not pending or not charges:
        return 0
    spare = allocation.on_the_way_to(lot_id, pending, [], account=CURRENT)
    return max(allocation.on_the_way_to(lot_id, pending, list(charges), account=CURRENT) - spare, 0)


def _plan_kept(lot_id: int, case, today) -> bool:
    from core import features

    if not features.enabled("payment_plans"):
        return case is not None and case.state == "payment_plan"
    from ledger import accounts, payment_plans

    account_id = accounts.case_account_id(case) if case is not None else None
    return payment_plans.plan_kept(lot_id, today, account_id=account_id)


STATE_WORDS = {
    "open": "Case open",
    "reminder_sent": "First notice sent",
    "second_reminder": "Second notice sent",
    "final_notice": "Final notice sent",
    "payment_plan": "Payment plan",
    "referred": "With counsel",
}


def is_sellers_case(case) -> bool:
    """Is this open case on an account other than today's owners' (a sale)?"""
    from comms import papermail

    return papermail.case_account_closed(case)


_UNSET = object()


def timeline(
    lot: Lot,
    *,
    today: datetime.date | None = None,
    case=None,
    policy=None,
    carried=_UNSET,
    hold=_UNSET,
) -> Timeline:
    """The home's place in the collection policy today. ``carried``: the
    home's carried-stage record in force (D169), and ``hold`` its hold, when
    already read."""
    from ledger import carried_stage, collection_holds, go_live

    today = today or timezone.localdate()
    policy = steps() if policy is None else policy
    owed, since, late = _past_due(lot.pk, today)
    if case is None:
        with system_access("collection timeline"):
            case = CollectionCase.objects.filter(lot=lot).exclude(state="closed").first()
    days = (today - since).days if since else 0
    t = Timeline(lot, owed, since, days, case, STATE_WORDS.get(case.state, "") if case else "")
    if not t.status:
        t.status = "No case"
    if case is not None and case.state == "referred" and not (owed > 0 and is_sellers_case(case)):
        return t  # with counsel: the legal panel on the case page
    rec = carried_stage.applying(
        lot.pk, today, **({} if carried is _UNSET else {"record": carried})
    )
    if rec is not None and case is not None and is_sellers_case(case):
        rec = None
    t.carried = rec
    if rec is not None and rec.stage == "attorney":
        t.status, t.with_attorney = carried_stage.ATTORNEY_STATUS, True
        return t  # no reminder, notice or step from the portal
    t.hold = collection_holds.in_force(lot.pk) if hold is _UNSET else hold
    if t.hold is not None:
        t.status, t.paused = collection_holds.words(t.hold), True
        return t
    if case is not None and owed > 0 and is_sellers_case(case):
        # BUG-005 (0.55.0 full check): the open case is the previous owners'
        # (a sale left it with their account). Its letters never count toward
        # the current owners' notices, and no step is offered until it closes.
        t.status = (
            "The open case is the previous owners': close it before notices to the current owners"
        )
        if case.state == "referred":
            t.status = (
                "The open case is the previous owners', with the attorney: notices to the current "
                "owners wait until it is closed. Closing it starts statements and notices to the "
                "previous owners again"
            )
        return t
    if case is not None and _plan_kept(lot.pk, case, today):
        t.status, t.paused = "Paused: payment plan in good standing", True
        return t
    if case is not None and case.state == "payment_plan":
        t.status = "Payment plan behind: the daily check ends it"
        return t
    if owed <= 0:
        held, soonest = go_live.held_now(lot.pk, today, account=CURRENT)
        if held > 0:
            t.past_due_cents, t.paused = held, True
            t.status = go_live.paused_words(today, soonest)
            return t
    if owed <= 0 or not policy or not active():
        return t
    minimum = rule(MIN_RULE) or 0
    if owed < minimum:
        t.status += f" · below the policy's minimum ({format_cents(minimum)})"
        return t
    # The previous manager's notices count as sent (D169); the
    # portal's own letters on the case come on top.
    letters = {**carried_stage.letters_sent(rec), **_letters(case)}
    notice_days = int(rule("collections.notice_days") or 10)
    previous: datetime.date | None = None
    # A home whose notices began with the previous manager keeps its place (D169). For the
    # others the notices' days start when the go-live grace period ends (D-PRACTICE-YEAR).
    start, let_go = go_live.notices_start(late, today, minimum)
    if carried_stage.letters_sent(rec):
        start, let_go = since, False
    for step in policy:
        key = step["key"]
        begins = since if key == REMINDER else start
        due = begins + datetime.timedelta(days=step["days"]) if step["days"] is not None else None
        if key == REMINDER:
            # Done, or impossible: nobody on the deed gets email (the first notice
            # goes by mail instead).
            if (
                letters
                or carried_stage.reminder_sent(rec)
                or _reminded(lot.pk, since)
                or not reminder_emails(lot)
            ):
                continue
        elif key in LETTER_OF:
            sent = letters.get(LETTER_OF[key])
            if sent is not None:
                previous = sent
                continue
            after = previous + datetime.timedelta(days=notice_days) if previous else None
            due = max(d for d in (due, after, start) if d is not None)
        else:  # REFER
            if previous is None or LetterKind.FINAL not in letters:
                continue  # the final notice comes first
            after = previous + datetime.timedelta(days=notice_days)
            due = max(d for d in (due, after) if d is not None)
        t.next_key, t.next_label, t.due_on = key, step["label"], due
        if key != REMINDER and let_go:
            t.counted_from = start
        return t
    return t


def timelines(*, today: datetime.date | None = None) -> dict[int, Timeline]:
    """Every home with something past due, by lot id."""
    from ledger.services import balances

    today = today or timezone.localdate()
    policy = steps()
    with system_access("collection timeline"):
        lots = {lot.pk: lot for lot in Lot.objects.all()}
        cases = {
            c.lot_id: c for c in CollectionCase.objects.exclude(state="closed").select_related()
        }
    from ledger import carried_stage, collection_holds

    carried = carried_stage.in_force_map()
    holds = collection_holds.in_force_map()
    out = {}
    for lot_id in balances():
        if lot_id not in lots:
            continue
        t = timeline(
            lots[lot_id],
            today=today,
            case=cases.get(lot_id),
            policy=policy,
            carried=carried.get(lot_id),
            hold=holds.get(lot_id),
        )
        if t.past_due_cents > 0 or t.case is not None:
            out[lot_id] = t
    return out


def may_take(user, t: Timeline) -> bool:
    """Whether ``user`` may click this home's next step here (referral is the
    board's decision on the case page)."""
    from core import conflicts

    if not t.next_key or t.next_key == REFER:
        return False
    if not can(user, "collections.manage"):
        return False
    return not conflicts.own_matter(user, t.lot)


# --- Taking a step (one click) -----------------------------------------------------------------


@dataclass
class StepResult:
    kind: str  # "reminder" or "letter"
    case: CollectionCase | None = None
    pdf: bytes | None = None
    letter_kind: str = ""
    mailing: object = None
    emailed: int = 0


def take_step(lot: Lot, step: str, *, actor, request=None, paper: bool = True) -> StepResult:
    """Do the home's due step: the one the person clicked must still be the
    next step (a stale page or a double click does nothing twice)."""
    from core import conflicts

    require(actor, "collections.manage")
    conflicts.refuse(
        actor,
        lot,
        area="collection",
        action=f"step_{step}",
        request=request,
        error=CollectionPolicyError,
    )
    t = timeline(lot)
    if not t.next_key or t.next_key != step:
        raise CollectionPolicyError("That step is no longer this home's next step; reload.")
    if not t.due:
        raise CollectionPolicyError(f"That step is due on {t.due_on:%B %-d, %Y}, not yet.")
    if step == REFER:
        raise CollectionPolicyError("Referral is the board's decision on the case page.")
    if step == REMINDER:
        return StepResult("reminder", emailed=send_reminder(lot, actor=actor, request=request))
    return _letter(lot, t, actor=actor, request=request, paper=paper)


def _letter(lot, t, *, actor, request, paper):
    from ledger import accounting as acc
    from ledger import services

    case = t.case
    if case is None:
        try:
            case = services.open_case(lot=lot, actor=actor, request=request)
        except services.LedgerError as exc:
            raise CollectionPolicyError(str(exc)) from exc
    if acc.next_letter(case) != LETTER_OF[t.next_key]:
        raise CollectionPolicyError("The case's letters are out of step; use the case page.")
    try:
        data, kind = acc.generate_case_letter(case, actor=actor, request=request)
    except acc.AccountingError as exc:
        raise CollectionPolicyError(str(exc)) from exc
    result = StepResult("letter", case=case, pdf=data, letter_kind=kind)
    if paper and can(actor, "mail.print"):
        from comms import services as comms

        letter = CollectionLetter.objects.unscoped("timeline letter").get(case=case, kind=kind)
        try:
            result.mailing = comms.paper_copy_of_case_letter(letter, actor=actor, request=request)
        except ValueError:
            result.mailing = (
                None  # the letter stands; the case page offers the copy again (never after a sale)
            )
    return result


def reminder_email(lot: Lot, owed: int, today, *, has_login: bool = True) -> tuple[str, str]:
    """The courtesy reminder (automatic day or "Send reminder now"): the home,
    the amount past due on the day, what to do and the link to the account
    (0.60.0). The owners' own home only; never a legal notice's wording. An owner without
    a login gets no signed-in links, but how to pay and to sign up instead. No pay code:
    only a statement carries one (D-PAY-CODE)."""
    from core.site_name import short_name

    home = lot.label
    amount = format_cents(owed)
    day = f"{today:%B} {today.day}, {today.year}"
    subject = f"[{short_name()}] A friendly reminder: {amount} past due for {home}"[:200]
    from payments.services import email_pay_lines

    account = f"{settings.PORTAL_BASE_URL}{reverse('my_account')}"
    # Online first (owner 2026-12-04): the pay link, autopay, then a check
    # only while checks are accepted.
    if has_login:
        pay = email_pay_lines(
            pay_link=account,
            check_where="Your account page says who to make it out to and where to send it.",
        )
        see = f"See your account:\n{account}"
    else:
        from ledger.statement_email import no_login_lines

        pay = email_pay_lines(pay_link=account, online=False)
        see = "\n".join(no_login_lines())
    body = (
        f"Our records show {amount} past due on the account for {home} as of {day}.\n\n"
        "Please pay the past-due amount when you can. If you have already paid, thank you; "
        "there is nothing more to do.\n\n"
        + ("\n".join(pay) + "\n\n" if pay else "")
        + see
        + f"\n\n-- \n{settings.SITE_NAME}"
    )
    return subject, body


def send_courtesy_email(lot: Lot, emails, owed: int, today) -> int:
    """The month's reminder for a home, recorded only once the mail service
    took it for at least one owner (or the pre-launch hold keeps it): one that
    failed is tried again, and the record of the failure is kept (SIR-6301). Two
    at once wait for each other. How many of the addresses it took."""
    from django.core.mail import EmailMessage

    from comms import mailhold
    from core.locks import lock
    from ledger import collection_holds
    from ledger.models_auto import CollectionHold

    without = set(emails) & _reminder_recipients(lot)[1]
    period = today.strftime("%Y-%m")
    with transaction.atomic():
        lock(CourtesyReminder, lot.pk)
        lock(CollectionHold, lot.pk)  # a hold placed since the run began counts
        if held := collection_holds.refusal(lot.pk):
            raise CollectionPolicyError(held)
        with system_access("courtesy reminder: sent this month"):
            if CourtesyReminder.objects.filter(lot=lot, period=period).exists():
                raise CollectionPolicyError("A reminder already went to this home this month.")
        words = {
            has_login: reminder_email(lot, owed, today, has_login=has_login)
            for has_login in (True, False)
        }
        taken = 0
        for email in sorted(emails):
            subject, body = words[email not in without]
            sent = EmailMessage(subject, body, None, [email]).send(fail_silently=True)
            taken += bool(sent or mailhold.held_on_purpose(email))
        if not taken:
            return 0
        CourtesyReminder.objects.create(lot=lot, period=period, amount_cents=owed)
    return taken


def send_reminder(lot: Lot, *, actor, request=None) -> int:
    """The reminder email for one home now: the courtesy email's words, once
    a month (the same record, so the automatic day never repeats it)."""
    from ledger import go_live
    from ledger.services import past_due

    today = timezone.localdate()
    owed = past_due(lot.pk, today, account=CURRENT)
    if owed <= 0:
        raise CollectionPolicyError("This account is not past due.")
    if go_live.past_due_not_held(lot.pk, today, account=CURRENT) <= 0:
        raise CollectionPolicyError(
            "Nothing past due is due a reminder: "
            f"{go_live.notice_words(lot.pk, today, account=CURRENT)}. "
            "No reminder until then."
        )
    owed = go_live.amount_to_ask(lot.pk, today, account=CURRENT)
    from ledger import carried_stage, collection_holds

    owed -= _on_the_way(lot.pk, _late_charges(lot.pk, today))
    if owed <= 0:
        raise CollectionPolicyError(
            "A bank payment on its way covers what is past due. No reminder is needed now."
        )
    # As the automatic reminder: never what is agreed or about to be paid (#760).
    owed = min(owed, _to_ask_for(lot.pk, today)[1])
    if owed <= 0:
        raise CollectionPolicyError(
            "A payment plan or an automatic payment covers what is past due. No reminder is "
            "needed now."
        )

    if carried_stage.with_attorney(lot.pk, today):
        raise CollectionPolicyError(carried_stage.ATTORNEY_REFUSAL)
    if held := collection_holds.refusal(lot.pk):
        raise CollectionPolicyError(held)
    emails = reminder_emails(lot)
    if not emails:
        raise CollectionPolicyError(
            "No owner of this home gets email; send the first notice by mail."
        )
    taken = send_courtesy_email(lot, emails, owed, today)
    if not taken:
        raise MailNotTaken(
            "The mail service did not take the reminder, so it is not recorded: try again later."
        )
    record_event(
        "collections.reminder_sent",
        actor=None if actor is SYSTEM else actor,
        request=request,
        target=lot,
        metadata={"lot_id": lot.pk, "count": taken},
    )
    return taken


# --- My items ----------------------------------------------------------------------------------


def my_items(user, today: datetime.date | None = None) -> list:
    """A step due on a home: for those who may take it (letters and reminders:
    collections.manage; referral: the board, collections.refer). Never one's
    own home (D65)."""
    from core import conflicts
    from core.dates import short_date
    from core.my_items import Item

    if not (can(user, "collections.manage") or can(user, "collections.refer")):
        return []
    if not active():
        return []
    today = today or timezone.localdate()
    from ledger import collection_auto

    lines = [t for t in timelines(today=today).values() if t.due]
    out = collection_auto.stopped_items(user)
    auto = collection_auto.notes(lines)
    for t in lines:
        taking, why = auto.get(t.lot.pk, (False, ""))
        if taking:
            continue  # the portal is about to (D-COLLECT-AUTO)
        perm = "collections.refer" if t.next_key == REFER else "collections.manage"
        if not can(user, perm) or conflicts.own_matter(user, t.lot):
            continue
        url = (
            reverse("collection_detail", args=[t.case.pk])
            if t.next_key == REFER and t.case
            else reverse("collections") + f"#home-{t.lot.pk}"
        )
        out.append(
            Item(
                "Collections",
                f"{t.next_label}: {t.lot.label}",
                f"{format_cents(t.past_due_cents)} past due {t.days_past_due} days; "
                + (
                    f"the portal left it to you because {why}"
                    if why
                    else f"due {short_date(t.due_on)} under the collection policy"
                ),
                url,
                "danger" if t.due_on < today else "warning",
                t.due_on,
            )
        )
    return out


# --- Referral packet ---------------------------------------------------------------------------

PACKET_LABEL = "Legal: referral packet"


# Notices sent, on the shared table grid (D180): date, what, amount.
_SENT = [(12, "<"), (None, "<"), (12, ">")]


def _former_owners_address(account_id, lot) -> str:
    """The first mailing address on file of the account's owners, never the
    home they sold ("" when there is none)."""
    from community.models import Account
    from community.services import former_owner_address
    from ledger.disbursements import payee_owners

    with system_access("referral packet: the former owners' address"):
        account = Account.objects.filter(pk=account_id).first()
        people = payee_owners(account) if account is not None else []
        found = (former_owner_address(person, lot) for person in people)
        return next((address for address in found if address), "")


def referral_packet_pdf(case: CollectionCase) -> bytes:
    """What counsel needs, as one PDF: a cover page (the home, the owners, the
    amount past due, the policy and the notices sent with their dates and
    amounts), then the statement of account and the whole ledger, all of the
    account the case concerns: after a sale the sellers', never the buyers'."""
    from community.models import Account, CommunityProfile
    from core import pdf
    from ledger import letters
    from ledger.go_live import past_due_parts
    from ledger.models import LedgerEntry
    from ledger.services import balance

    profile = CommunityProfile.get()
    lot = case.lot
    names, _salutation, address, account_number = letters._recipients(lot)
    from ledger.accounts import account_q, case_account_id

    account_id = case_account_id(case)
    sold_on = sale_recorded = None
    if is_sellers_case(case):
        names = letters._account_owners(account_id, lot)[0]
        address = _former_owners_address(account_id, lot)
        with system_access("referral packet: the case's account"):
            account = Account.objects.filter(pk=account_id).first()
        account_number = "none on record"  # never today's owners'
        if account is not None:
            account_number, sold_on = account.number, account.closed_on
            sale_recorded = account.closed_recorded_at
    today = timezone.localdate()
    # A balance held at go-live is named apart, also when it is all there is (SIR-514,
    # SIR-521).
    owed, held, since = past_due_parts(lot.pk, account=account_id)
    paras: list = [*letters._statement_letterhead(profile), ("gap", "")]
    paras += [
        ("title", "Referral packet for counsel"),
        ("normal", f"Prepared {timezone.localdate():%B %-d, %Y} · collection case #{case.pk}"),
        ("gap", ""),
        ("normal", f"Owners: **{pdf.plain(names)}**"),
        (
            "normal",
            f"Mailing address: **{pdf.plain(' '.join(address.splitlines()))}**"
            if address
            else "Mailing address: none on file for the former owners (never the home they sold).",
        ),
        ("normal", f"Home: **{pdf.plain(lot.legal_label)}** · account **{account_number}**"),
        (
            "normal",
            f"Amount past due: **{format_cents(owed)}** · balance "
            f"**{format_cents(balance(lot.pk, account=account_id))}**",
        ),
    ]
    if held > 0:
        paras.append(
            (
                "normal",
                "Held for the go-live period, and not in the amount past due: "
                f"**{format_cents(held)}**.",
            )
        )
    if sold_on is not None:
        paras.append(
            (
                "normal",
                f"The home was sold on {sold_on:%B %-d, %Y}; this is about the "
                "former owners' account.",
            )
        )
    if since:
        paras.append(
            (
                "normal",
                f"Oldest unpaid charge due {since:%B %-d, %Y} ({(today - since).days} days).",
            )
        )
    paras += [("gap", ""), ("subheading", "Collection policy")]
    for step in steps():
        when = f"{step['days']} days past due" if step["days"] is not None else "after notice"
        cite = f" ({step['citation']})" if step["citation"] else ""
        paras.append(("note", pdf.plain(f"{step['label']}: {when}{cite}")))
    paras += [("gap", ""), ("subheading", "Notices sent")]
    sent = CollectionLetter.objects.unscoped("referral packet").filter(case=case)
    for letter in sent:
        paras.append(
            (
                "row",
                pdf.grid(
                    [
                        f"{letter.generated_on:%Y-%m-%d}",
                        letter.get_kind_display(),
                        format_cents(letter.amount_cents),
                    ],
                    _SENT,
                ),
            )
        )
    if not sent:
        paras.append(("row", "None recorded."))
    reminders = CourtesyReminder.objects.unscoped("referral packet").filter(lot=lot)
    if since:
        reminders = reminders.filter(sent_at__date__gte=since)
    if sold_on is not None:
        # Later ones are the buyers'. Until the sale was recorded they went to the
        # sellers, still the owners on record (0.169 review SIR-653).
        theirs = Q(sent_at__date__lt=sold_on)
        if sale_recorded is not None:
            theirs |= Q(sent_at__lt=sale_recorded)
        reminders = reminders.filter(theirs)
    for r in reminders:
        paras.append(
            (
                "row",
                pdf.grid(
                    [
                        f"{timezone.localtime(r.sent_at):%Y-%m-%d}",
                        "Reminder email",
                        format_cents(r.amount_cents),
                    ],
                    _SENT,
                ),
            )
        )
    if account_id is not None:  # charges on no owner's account have no statement
        statement, _bal = letters.statement_paragraphs(
            lot, account=account_id, recipient=(names, address)
        )
        paras += [("pagebreak", ""), *statement]
    paras += [("pagebreak", ""), ("subheading", "Ledger")]
    entries = (
        LedgerEntry.objects.unscoped("referral packet")
        .filter(lot=lot)
        .filter(account_q(lot.pk, account_id))
    )
    running = 0
    ledger = [(12, "<"), (pdf.FLEX, "<"), (pdf.MONEY_W, ">"), (pdf.MONEY_W, ">")]
    paras.append(("rowhead", pdf.grid(["Date", "Entry", "Amount", "Balance"], ledger)))
    for e in entries.order_by("posted_on", "id"):
        running += e.amount_cents
        cells = [
            f"{e.posted_on:%Y-%m-%d}",
            pdf.plain(e.description),
            format_cents(e.amount_cents),
            format_cents(running),
        ]
        paras += [("row", line) for line in pdf.grid_rows(cells, ledger)]
    return pdf.render(paras, title=f"Referral packet {lot.legal_label}", margin=54)


def attach_referral_packet(case: CollectionCase, actor) -> None:
    """On referral (the case's "refer" step, from the case page or a board
    decision): keep the packet as it stood with the case's legal files, so
    counsel's record holds what was handed over. A failure never undoes the
    referral; the case page can still produce the packet."""
    import logging

    from django.core.files.uploadedfile import SimpleUploadedFile

    from documents.attachments import attach

    if not getattr(actor, "pk", None):
        return
    try:
        attach(
            case,
            SimpleUploadedFile(
                f"referral-packet-case-{case.pk}.pdf",
                referral_packet_pdf(case),
                "application/pdf",
            ),
            actor=actor,
            label=PACKET_LABEL,
            allowed={"pdf"},
        )
    except Exception:
        logging.getLogger(__name__).warning("referral packet not stored for case %s", case.pk)


def stored_packet(case: CollectionCase):
    from documents.attachments import attachments_for

    return attachments_for(case).filter(label=PACKET_LABEL).order_by("-id").first()
