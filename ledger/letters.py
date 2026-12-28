"""Account statements and delinquency notices (Milestone 4).

Laid out like the association's existing paper: letterhead, date, the owners'
names and mailing address, a "RE:" line, the letter, the signature block; and
an account statement in plain words (D43): the amount due and the date to pay
by, what it is made of (unless that only repeats the activity, catch-up #343),
what is paid ahead, how to pay (with a "Pay online"
QR code when online payments are on), the dated running-balance activity and
a tear-off remittance slip.

Wording is board-edited (LetterTemplate) with a fixed set of placeholders,
replaced by plain string substitution (never str.format, so a template can't
reach into Python objects). Nothing is sent from here: the board downloads,
prints and mails; each generation is audited.
"""

from __future__ import annotations

import calendar
import datetime
import re
from dataclasses import dataclass

from django.utils import timezone

from community.models import Account, CommunityProfile, Lot, Ownership
from community.rules import rule
from community.terms import official_text, term_text
from core import pdf
from core.money import format_cents
from core.scoping import system_access
from ledger.models import LedgerEntry, LetterKind, LetterTemplate

PLACEHOLDERS = {
    "owner_names": "Everyone on the deed, e.g. Pat & Sam Example",
    "salutation": "The first owner's name",
    "amount": "The amount past due",
    "days": "The notice period from Community settings, in words and figures",
    "date": "Today's date",
    "account_number": "The account number",
    "address": "The home's address, then its lot number in brackets",
    "contact": "The contact line from Community settings",
    "association": "The association's legal name",
}

DEFAULTS = {
    LetterKind.STATEMENT: (
        "",
        "Please note that there is an amount on your account that is currently past due. "
        "If this balance has already been paid, please disregard this notice. If you have any "
        "questions, please contact {contact}.",
        False,
    ),
    LetterKind.FIRST: (
        "DELINQUENT NOTICE",
        "According to the Association's records, your account shows a delinquency of {amount} "
        "for the monthly {terms} and/or late fees. The Association depends on every owner "
        "paying their share of the {terms} on time to keep up the community.\n\n"
        "Please bring your account current within {days} days from the date of this letter.\n\n"
        "If your records show a different amount, please review the attached statement of your "
        "account and contact {contact} right away so that we can look into it.",
        False,
    ),
    LetterKind.SECOND: (
        "DELINQUENT ASSOCIATION {TERMS} - SECOND NOTICE",
        "According to the Association's records, your account shows a delinquency of {amount} "
        "for the monthly {terms} and/or late fees. The Association depends on every owner "
        "paying their share of the {terms} on time.\n\n"
        "If payment is not received within {days} days from the date of this letter, the "
        "Association may refer the account for collection, which may include legal action.\n\n"
        "If your records show a different amount, please review the attached statement of your "
        "account and contact {contact} right away so that we can look into it.",
        True,
    ),
    LetterKind.FINAL: (
        "FINAL NOTICE BEFORE REFERRAL FOR COLLECTION",
        "Despite earlier notices, your account still shows a delinquency of {amount}. Unless "
        "the account is brought current within {days} days from the date of this letter, the "
        "Board intends to refer it for collection. Please contact {contact} now if you would "
        "like to discuss a payment plan.",
        True,
    ),
}

_TOKEN = re.compile(r"\{([a-z_]+)\}")
_NUMBER_WORDS = {
    5: "five",
    7: "seven",
    10: "ten",
    14: "fourteen",
    15: "fifteen",
    21: "twenty-one",
    30: "thirty",
    45: "forty-five",
    60: "sixty",
}


def template(kind: str) -> LetterTemplate:
    """The board's version, or the default wording (not saved until edited)."""
    found = LetterTemplate.objects.filter(kind=kind).first()
    if found:
        return found
    subject, body, certified = DEFAULTS[kind]
    # The default wording names the charge with the covenants' official title
    # (D42, D-EVERYDAY-TERM): these are delinquency notices, legal papers.
    subject, body = official_text(subject), official_text(body)
    default = LetterTemplate(kind=kind, subject=subject, body=body, certified=certified)
    default.is_default = True
    return default


def fill(text: str, values: dict[str, str]) -> str:
    """Replace known {placeholders}; anything else is left as written."""
    return _TOKEN.sub(lambda m: values.get(m.group(1), m.group(0)), text)


def _days_text(days: int) -> str:
    word = _NUMBER_WORDS.get(days)
    return f"{word} ({days})" if word else str(days)


def _recipients(lot: Lot, account_id: int | None = None):
    """Owners' names and the mailing address (an owner's own mailing address
    if they gave one, else the lot), and the number of the account the letter
    is about: ``account_id``, else the one open today (with a sale recorded
    ahead that is still the seller's)."""
    from ledger.accounts import current_account_id

    with system_access("letter recipients"):
        owners = list(
            Ownership.objects.active()
            .filter(lot=lot)
            .select_related("person")
            .order_by("start_date", "pk")
        )
        people = [o.person for o in owners]
        # D44: an owner's own postal address (structured, else one typed
        # before D44), else the home's address.
        from community.services import home_mailing_address, postal_address
        from ledger.accounts import current_account_id

        mailing = ""
        for p in people:
            address, source = postal_address(p, lot)
            if source in ("structured", "old"):
                mailing = address
                break
        # The account open today, also once a later sale is on record (0.161 review SEC-003).
        account = Account.objects.filter(pk=account_id or current_account_id(lot.pk)).first()
    names = " & ".join(p.display_name for p in people) or "The Owner"
    salutation = people[0].display_name if people else "Owner"
    address = mailing or home_mailing_address(lot)
    return names, salutation, address, account.number if account else f"Lot {lot.number}"


def _letterhead(profile) -> list[tuple[str, str]]:
    """The house letterhead (0.58.0): the first Letters and certificates line
    beside the logo, the other lines in the footer."""
    return pdf.letterhead()


STATEMENT_MARGIN = 54  # 3/4 inch, so a typical statement fits on one page (D43)
# The statement's tables on one grid (D180, owner 2026-12-08: the tables
# "space out so they align properly"): every table spans the text width, the
# amounts end at the same right edge, money columns are the same width, the
# description takes what is left and wraps or ends with an ellipsis.
_M = (pdf.MONEY_W, ">")
_MADE_OF = [(11, "<"), (pdf.FLEX, "<"), (12, "<"), _M, _M]
_ACTIVITY = [(12, "<"), (pdf.FLEX, "<"), _M, _M, _M]
# The room for what happened, and the month a charge's title ends with.
_WHAT_W = pdf.ROW_CHARS - 12 - 3 * pdf.MONEY_W - 4 * pdf.COL_GAP
_LONG_MONTH = re.compile(rf"\b({'|'.join(calendar.month_name[1:])}) (\d{{4}})$")
_SLIP = [(pdf.FLEX, "<"), (17, "<"), (16, ">")]
_AHEAD = [(30, "<"), (16, "<"), _M, (pdf.FLEX, "<")]
_COMING = [(11, "<"), (pdf.FLEX, "<"), (16, "<"), _M]
_WHOLE = [(12, "<"), (pdf.FLEX, "<")]  # a note under a table row


def _g(cols, *cells) -> str:
    return pdf.grid(list(cells), cols)


def _rows(style: str, cols, *cells) -> list[tuple[str, str]]:
    """One table row, its description wrapped whole onto further rows (200
    characters at most, so no word of a charge is lost)."""
    return [(style, line) for line in pdf.grid_rows(list(cells), cols, max_lines=12)]


def _long(d: datetime.date) -> str:
    return f"{d:%B} {d.day}, {d.year}"


def _short(d: datetime.date) -> str:
    return f"{d:%b} {d.day}, {d.year}"


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _one_line(text: str) -> str:
    return " ".join((text or "").split())


def _activity_text(entry, online: dict[int, str] | None = None) -> str:
    """What a line of the account is, in the words owners use: "Assessment -
    November 2026" rather than the posting's full description; a payment
    with its check number; an online payment as "Online payment (credit
    card)" from ``online`` (ledger.services.owner_entry_text), never with
    Stripe's code."""
    from ledger.allocation import charge_title

    if online and entry.pk in online:
        return _one_line(online[entry.pk])
    if entry.kind in ("assessment", "late_fee", "resale_fee"):
        text = charge_title(entry)
    else:
        text = entry.description
    if entry.kind == "payment" and entry.reference:
        text = f"{text} #{entry.reference}"
    text = _one_line(text)
    if entry.kind == "assessment" and len(text) > _WHAT_W:
        # "... - Dec 2026" rather than a second line for the year.
        text = _LONG_MONTH.sub(lambda m: f"{m[1][:3]} {m[2]}", text)
    return text


def _online_from() -> str:
    """What a statement made before the portal takes any money adds to "Pay
    online": the first day it does (#457 SIR-536); "" from then on."""
    from ledger import go_live

    return go_live.online_from()


def _pay_online(lot: Lot):
    """The "Pay online" QR block, or None when online payments are not
    usable or the site address is unknown (D43)."""
    from core.qr import matrix
    from payments.services import fees_short, statement_pay_url

    url = statement_pay_url(lot)
    if not url:
        return None

    return pdf.QrBlock(
        matrix(url),
        caption=(
            f"**Pay online{_online_from()}: the quickest way to pay**",
            fees_short(),
        ),
        steps=(("Scan, or sign in at", pdf.portal_address()), ("Then open", "My account")),
    )


def _pay_code_block(lot: Lot, account: int | None = None):
    """A mailed statement's pay code and QR code (D-PAY-CODE, feature
    ``statement_pay_codes``): a new code for every statement printed; it lets
    whoever holds it pay this home's amount due without signing in. The
    caller (``statement_qr``) checks the feature is on and that no owner of
    the home has a sign-in (owner 2026-12-20: only for people without an
    account). None when no code could be issued."""
    from accounts.rollout import format_code
    from core.qr import matrix
    from payments import pay_codes
    from payments.services import fees_short

    raw = pay_codes.issue(lot, account=account)
    if not raw:
        return None
    return pdf.QrBlock(
        matrix(pay_codes.open_url(raw)),
        caption=(
            f"**Pay online{_online_from()}: no sign-in needed**",
            f"{fees_short()} Keep your pay code private.",
        ),
        steps=(
            ("Scan, or go to", pdf.short_address(pay_codes.entry_url())),
            ("Your pay code", format_code(raw)),
        ),
    )


def _pay_page_block():
    """The /pay page's QR code, for a statement of a home without a sign-in
    that carries no pay code of its own (an emailed copy, a preview, or a
    copy the board prints for the home: codes are only made for the final
    mailed print, release 0.146 review SIR-001/SIR-505). It never promises a
    code: an owner without one is told whom to ask."""
    from core.qr import matrix
    from payments import pay_codes
    from payments.services import fees_short

    contact = pdf.board_contact()
    ask = f"No code? Contact {pdf.plain(contact)}." if contact else "No code? Ask the board."
    return pdf.QrBlock(
        matrix(pay_codes.entry_url()),
        caption=(
            f"**Pay online{_online_from()}: no sign-in needed**",
            f"Type the pay code from your latest statement or statement email. {ask}",
            fees_short(),
        ),
        steps=(("Scan, or go to", pdf.short_address(pay_codes.entry_url())),),
    )


def statement_qr(lot: Lot, account, *, pay_code: bool):
    """The one QR code on a statement (owner 2026-12-20: "every printed
    statement/mailed statement should include a QR code that either takes
    them to login to pay (if there's an active account), or to the /pay
    page"), or None when online payments are not usable.

    A statement of a home where no owner has signed up, while pay codes are
    on, goes to the pay page (signing in would lead nowhere): with its own
    new code when it is the final mailed print of the account open today
    (SIR-501: a former owner's statement must never pay the buyer's
    account), else the plain /pay page (an emailed copy, a preview, a copy
    the board prints). Every other statement goes to sign in and pay
    (``_pay_online``): a home with an account; while pay codes are off, as
    /pay does not exist then; and a former owner's statement, as /pay only
    ever pays the account open today."""
    from ledger.accounts import current_account_id
    from payments import pay_codes

    if (
        account == current_account_id(lot.pk)
        and pay_codes.enabled()
        and not pay_codes.home_has_login(lot.pk)
    ):
        block = _pay_code_block(lot, account) if pay_code else None
        return block or _pay_page_block()
    return _pay_online(lot)


def _home_signed_up(lot: Lot) -> bool:
    from payments import pay_codes

    return pay_codes.home_has_login(lot.pk)


def _checks_accepted() -> bool:
    from payments.services import checks_accepted

    return checks_accepted()


def _no_check_how_to_pay(profile) -> str:
    """How to pay when no QR code is printed: online when it is usable,
    else whom to contact (no check while checks are not accepted)."""
    from payments.services import ONLINE_METHODS, online_payments_enabled

    if online_payments_enabled():
        return (
            f"**Pay online{_online_from()}:** go to {pdf.portal_address()}, sign in and open "
            f"My account. Pay {ONLINE_METHODS}."
        )
    contact = (profile.letter_contact or "").strip()
    return (
        f"Please contact {pdf.plain(contact)} to arrange payment."
        if contact
        else ("Please contact the board to arrange payment.")
    )


# The statement's modes (0.89.0, owner's privacy decision on review Q2): the owner's
# own statement, or the same document as a resale certificate's Attachment A, which
# shows the open charges and the balance as of the certificate's date only: no account
# number, no payment history, no paying instructions or slip.
OWNER_STATEMENT = "owner"
FOR_RESALE_CERTIFICATE = "resale_certificate"


def statement_paragraphs(
    lot: Lot,
    *,
    since=None,
    as_of=None,
    recipient: tuple[str, str] | None = None,
    opening: list | None = None,
    mailed: bool = False,
    account: int | None = None,
    mode: str = OWNER_STATEMENT,
    paper_fee: tuple = (),
    pay_code: bool = False,
    side: tuple = (),
    certified: bool = False,
) -> tuple[list, int]:
    """The statement page of the current owners' account (D33-acctfix-1: a
    former owner's entries and credit are never on it); returns (paragraphs,
    amount due).

    Laid out for someone who is not an accountant (D43): a box with the
    amount due and the date to pay by (or the credit), what that amount is
    made of (each open charge and what is left on it; left out when it would
    only repeat the activity, catch-up #343), what is paid ahead,
    how to pay (a "Pay online" QR code when online payments are on, and by
    check), the account activity with a running balance, and the tear-off
    slip at the foot of the last page. A ``certified`` one goes by mail whatever they
    choose, so it never asks (#553). Amounts and entries are exactly the
    account's; only the wording and layout are the statement's own."""
    from ledger import allocation
    from ledger.accounts import MOVED_AWAY, account_q, current_account_id
    from ledger.services import moved_notes, owner_entry_text, upcoming_charges

    profile = CommunityProfile.get()
    as_of = as_of or timezone.localdate()
    owner_since = since
    since = since or datetime.date(2000, 1, 1)
    if mode not in (OWNER_STATEMENT, FOR_RESALE_CERTIFICATE):
        raise ValueError("Unknown statement mode.")
    certificate = mode == FOR_RESALE_CERTIFICATE
    names, _salutation, address, account_number = _recipients(lot, account)
    if recipient is not None:
        # A paper statement (0.55) names the owners on that letter and the
        # address it is mailed to.
        names, address = recipient
    # ``account``: one ownership account (a resale certificate's, pinned when
    # it was requested, review C-1); else the account open today.
    # What a closed account's statement leaves out is about today's owners: the
    # next charge, the past-due message and the go-live line (0.169 review EXP-002).
    current = current_account_id(lot.pk)
    account = account or current
    ours = account == current
    if not ours:
        with system_access("statement: the account's number"):
            account_number = (
                Account.objects.filter(pk=account).values_list("number", flat=True).first()
                or account_number
            )
    if certificate:
        names, address = _account_owners(account, lot)
    with system_access("statement entries"):
        mine = (
            LedgerEntry.objects.filter(lot=lot)
            .filter(account_q(lot.pk, account))
            .exclude(MOVED_AWAY)
        )
        forward = sum(mine.filter(posted_on__lt=since).values_list("amount_cents", flat=True))
        entries = list(mine.filter(posted_on__gte=since, posted_on__lte=as_of))
    balance = forward + sum(e.amount_cents for e in entries)
    stamped = pdf.current_layout() == pdf.STAMPED
    amount = max(balance, 0)
    street = _one_line(lot.street_address)

    # Open charges of this account: due by today (what the amount is made
    # of), from before this ownership (one line), and not due yet.
    charges = allocation.charges(lot.pk, open_only=False, account=account)
    open_rows = [c for c in charges if c.open_cents > 0 and not c.reversed]
    before_rows = [c for c in open_rows if owner_since and c.due_on < owner_since]
    before = sum(c.open_cents for c in before_rows)
    due_rows = [c for c in open_rows if c not in before_rows and c.due_on <= as_of]
    paid_ahead = [
        c
        for c in charges
        if c.due_on > as_of and c.open_cents < c.original_cents and not c.reversed
    ]
    coming = [c for c in open_rows if c.due_on > as_of and c not in paid_ahead]
    # A payment plan being kept is never asked for in full (#653). The resale certificate's
    # copy goes to the buyer: it never speaks of the seller's plan or automatic payments.
    from ledger import payment_plans, plan_money

    later, plan_words, still = 0, "", None
    if balance > 0 and not certificate:
        later, plan_words = payment_plans.statement_words(lot.pk, account, as_of)
        plan = payment_plans.kept_plan(lot.pk, account, as_of)
        if plan is not None:
            # Months whose money went to the plan's older charges were paid (D-PLAN-KEPT).
            stands = plan_money.standing(plan, as_of)
            due_days = {c.entry.pk: c.due_on for c in charges}
            still = {pk: due_days.get(pk, stands.days[pk]) for pk in stands.others}
    # What a raise left open may wait for the home's yearly automatic payment, which takes it
    # (#674, #806): the portal asks for it nowhere else either.
    takes = _yearly_takes(lot.pk, account) if balance > 0 and ours and not certificate else set()
    raised = [c for c in due_rows if c.entry.pk in takes and (still is None or c.entry.pk in still)]
    asked = {c.entry.pk: c.due_on for c in open_rows} if still is None else still
    overdue = [day for pk, day in asked.items() if day < as_of and pk not in takes]
    past_due_since = min(overdue) if balance > 0 and overdue else None
    if still is None:
        others = [c.due_on for c in due_rows if c.entry.pk not in takes]
    else:
        others = [day for pk, day in still.items() if day <= as_of and pk not in takes]
    pay_by = min(others, default=as_of)
    from ledger.services import dues_current_amount

    dues_cents = dues_current_amount(as_of) or 0  # the amount in effect (D149)
    due_day = min(rule("dues.due_day") or 1, 28)

    # House style (0.58.0): the title between the letterhead and the window,
    # then the owners at the envelope window.
    # Compact (D180): the account number and the home beside the window.
    title = "Opening statement" if opening is not None else "Account statement"
    # Mailed on its own first page: a small "Go paperless" box beside the address
    # instead of the prefer-email box (owner 2026-12-23). A former owner's
    # statement is worded for no single home, as that box is.
    paperless = (
        pdf.paperless_box("statement", lot=lot, account=account_number, ask_board=not ours)
        if stamped and mailed and not certified
        else None
    )
    paras: list = pdf.letter_top(
        paperless=paperless,
        recipient=[
            pdf.plain(names),
            *[pdf.plain(x.strip()) for x in address.splitlines() if x.strip()],
        ],
        # A little more room between the title and the names (owner 2026-12-08).
        above=[
            ("title", f"{title} as of {_long(as_of)}"),
            *([] if stamped else [("space", ""), ("gap", ""), ("gap", "")]),
        ],
        side=(
            [f"Home **{pdf.plain(_one_line(lot.legal_label))}**"]
            if certificate
            else [
                f"Account number **{pdf.plain(account_number)}**",
                f"Home **{pdf.plain(_one_line(lot.legal_label))}**",
                *side,
            ]
        ),
        later=f"{title} as of {_long(as_of)} | {street} | Account number {account_number}",
    )
    # The opening statement (D169): what was carried over first.
    paras += list(opening or [])

    # 1. The summary box.
    from payments import opening_hold

    unknown = opening_hold.balance_unknown(lot.pk)
    nothing = opening_hold.nothing_to_pay(lot.pk)
    paras += [("gap", ""), ("box_start", "")]
    if balance > 0:
        paras.append(("big", f"Amount due: {format_cents(amount)}"))
        if plan_words:
            paras.append(("normal", f"**{pdf.plain(plan_words)}**"))
        if raised:
            paras.append(
                (
                    "normal",
                    f"The {format_cents(sum(c.open_cents for c in raised))} the amount rose by "
                    "can wait: your yearly automatic payment takes it.",
                )
            )
        # What is left to ask for today when nothing else is open: an installment within its
        # grace days. The last one's sentence asks for it itself.
        rest = balance - later - sum(c.open_cents for c in raised)
        said = rest <= 0 or payment_plans.PAY_NOW in plan_words
        if later >= balance or ((plan_words or raised) and not others and said):
            pass  # the sentence above says it all
        elif past_due_since:
            paras.append(
                (
                    "normal",
                    f"**Past due since {_long(past_due_since)}.** Please pay as soon as you can.",
                )
            )
        else:
            paras.append(("normal", f"Pay by: **{_long(pay_by)}**"))
    elif balance < 0:
        paras.append(("big", f"You have a credit of {format_cents(-balance)}. {nothing}."))
        see = " (see Paid ahead below)" if dues_cents else ""
        if ours:  # the home's next charges are never a former owner's (SIR-652)
            paras.append(("normal", f"Your credit pays your next charges automatically{see}."))
            from ledger import prepaid_gap

            short = "" if certificate else prepaid_gap.line_for_account(account, as_of)
            if short:  # #674
                paras.append(("note", f"**{pdf.plain(short)}**"))
    else:
        paras.append(("big", f"{nothing}." + ("" if unknown else " Thank you.")))
    if unknown:
        paras.append(("note", f"**{pdf.plain(opening_hold.STATEMENT_NOTE)}**"))
    if dues_cents and ours:
        nxt = upcoming_charges(0, lot_id=lot.pk, months=1, on=as_of)
        text = term_text(
            f"The monthly {{term}} of {format_cents(dues_cents)} is due on the {_ordinal(due_day)}"
        )
        if nxt and nxt[0].amount_cents != dues_cents:
            text += (
                f" of each month; the next, {format_cents(nxt[0].amount_cents)} from "
                f"{nxt[0].due_on:%B %Y}, is due {_long(nxt[0].due_on)}."
            )
        else:
            text += f" of each month; the next is due {_long(nxt[0].due_on)}." if nxt else "."
        paras.append(("note", text))
    past_due_amount = _past_due(lot, as_of) if ours else 0
    past_due_amount -= sum(c.open_cents for c in raised if c.due_on < as_of)
    if past_due_amount > 0 and not (balance > 0 and plan_words):
        message = fill(template(LetterKind.STATEMENT).body, _values(lot, past_due_amount))
        paras.append(("note", pdf.plain(message)))
    if (paperless is not None or certified) and paper_fee:
        # What this paper copy cost (D-PAPERFEE), next to the amount due.
        paras.append(("note", f"**{pdf.plain(' '.join(paper_fee))}**"))
    paras.append(("box_end", ""))
    after_box = len(paras)

    # 2. What the amount is made of. Left out when it would only repeat the account activity
    # below (owner 2026-12-20, catch-up #343): nothing brought forward, no payments or credits
    # in the period, and every open charge due is new on this statement. A resale
    # certificate's attachment has no activity, so it always keeps it.
    new_here = {e.pk for e in entries}
    only_repeats = (
        not certificate
        and balance > 0
        and forward == 0
        and not before
        and bool(entries)
        and all(e.amount_cents > 0 for e in entries)
        and bool(due_rows)
        and all(getattr(c.entry, "pk", None) in new_here for c in due_rows)
        and all(c.open_cents == c.original_cents for c in due_rows)
        and balance == sum(c.open_cents for c in due_rows)
    )
    if (due_rows or before or balance > 0) and not only_repeats:
        paras += [
            ("subheading", "What this amount is made of"),
            ("rowhead", _g(_MADE_OF, "Charge", "What for", "Was due", "Charged", "Left to pay")),
        ]
        if before:
            paras.append(
                (
                    "row",
                    _g(_MADE_OF, "", "From before your ownership", "", "", format_cents(before)),
                )
            )
        for c in due_rows:
            paras += _rows(
                "row",
                _MADE_OF,
                c.number,
                _one_line(c.title) + ("  partly paid" if c.status == "partial" else ""),
                _short(c.due_on),
                format_cents(c.original_cents),
                format_cents(c.open_cents),
            )
        rest = balance - before - sum(c.open_cents for c in due_rows)
        if rest:
            label = "Paid ahead on charges not due yet" if rest < 0 else "Other balance"
            paras.append(("row", _g(_MADE_OF, "", label, "", "", format_cents(rest))))
        paras += [
            ("rowhead", _g(_MADE_OF, "", "Amount due", "", "", format_cents(balance))),
            (
                "note",
                "Charged is each charge's full amount; Left to pay is what is still open on it.",
            ),
        ]

    # 3. Paid ahead (a prepayment draws down month by month, D30) and
    # charges not due yet.
    credit_left = (
        allocation.unapplied_credit(lot.pk, account=account) if balance < 0 and ours else 0
    )
    covered = []
    if credit_left and dues_cents:
        months = min(12, credit_left // dues_cents + 1)
        covered = upcoming_charges(-credit_left, lot_id=lot.pk, months=months, on=as_of)
    if paid_ahead or credit_left:
        paras += [
            ("subheading", "Paid ahead"),
            (
                "note",
                term_text(
                    "Your credit pays these monthly {terms} automatically as each one comes due:"
                ),
            ),
        ]
        for c in paid_ahead:
            state = (
                "covered by your credit"
                if c.open_cents <= 0
                else f"partly covered, {format_cents(c.open_cents)} left to pay"
            )
            paras.append(
                (
                    "row",
                    _g(
                        _AHEAD,
                        _one_line(c.title),
                        "due " + _short(c.due_on),
                        format_cents(c.original_cents),
                        state,
                    ),
                )
            )
        used = 0
        for u in covered:
            if not u.covered_by_credit:
                break
            used += u.amount_cents
            title = term_text(f"{{Term}} {allocation.DASH} {u.due_on:%B %Y}")
            paras.append(
                (
                    "row",
                    _g(
                        _AHEAD,
                        title,
                        "due " + _short(u.due_on),
                        format_cents(u.amount_cents),
                        "covered by your credit",
                    ),
                )
            )
        left = credit_left - used
        if left > 0:
            nxt = next((u for u in covered if not u.covered_by_credit), None)
            paras.append(
                (
                    "note",
                    f"The remaining {format_cents(left)} of your credit goes toward the "
                    + term_text("{term}")
                    + " due "
                    f"{_long(nxt.due_on)}."
                    if nxt
                    else f"{format_cents(left)} of your credit is still to be used.",
                )
            )
    if coming:
        paras.append(("subheading", "Charges not due yet (not in the amount due)"))
        for c in coming:
            paras.append(
                (
                    "row",
                    _g(
                        _COMING,
                        c.number,
                        _one_line(c.title),
                        "due " + _short(c.due_on),
                        format_cents(c.open_cents),
                    ),
                )
            )

    if certificate:
        # Q2: no paying instructions, payment history or slip on a certificate.
        note = (
            "note",
            "Prepared for a resale certificate: the open charges and the balance as of "
            f"{_long(as_of)}. The account number and payment history are left out.",
        )
        return [*paras, ("gap", ""), note], balance

    # 4. How to pay (owner 2026-12-04, "push people towards online
    # payments"): online first (the QR code), then autopay; a check only as a
    # short last line, and only while checks are accepted.
    from payments.services import AUTOPAY_LINE, autopay_on, check_lead, online_payments_enabled

    remit = [line.strip() for line in (profile.remit_to or "").splitlines() if line.strip()] or [
        profile.legal_name
    ]
    how_to_pay = len(paras)
    paras.append(("subheading", "How to pay"))
    # D-PAY-CODE: a printed statement carries its own new pay code (pay
    # without signing in) while the feature is on.
    # Only a statement going into a mailing (``pay_code``, release 0.146 review
    # SIR-001/SIR-505): never a download, preview, notice or reprint, so
    # nobody can make a working code at will. Only for the account open today
    # (SIR-501: a former owner's statement must never pay the buyer's account).
    qr = statement_qr(lot, account, pay_code=pay_code)
    online = qr is not None or online_payments_enabled()
    # The tear-off slip's head follows online payments (friendly wording 0.86.0);
    # kept here because `online` is reused for the activity table below.
    slip_head = "Paying by check?" if online else "Pay by check:"
    if qr is not None:
        paras.append(("qr", qr))
    elif online:
        paras.append(("note", _no_check_how_to_pay(profile)))
    if online and autopay_on():
        paras.append(("note", f"**Autopay:** {AUTOPAY_LINE}"))
    checks = _checks_accepted()
    if checks:
        paras.append(
            (
                "note",
                f"{check_lead(online)}Make it payable to **{pdf.plain(profile.legal_name)}**, "
                f"write account **{pdf.plain(account_number)}** on it and mail it with the slip "
                f"below to {pdf.plain(', '.join(remit))}. Allow 10 to 15 business days.",
            )
        )
    elif not online:
        paras.append(("note", _no_check_how_to_pay(profile)))
    from ledger import go_live

    grace = go_live.owner_line(lot.pk) if ours else ""
    if grace:
        paras.append(("note", pdf.plain(grace)))
    if ours and not mailed and not past_due_amount and _home_signed_up(lot):
        # The copy read on the portal or by email: no phone number (owner
        # 2026-12-03); questions go to Ask the board, a logged request.
        # Only where an owner of the home has signed up: an emailed copy to
        # a home without one points to the board's contact below instead
        # (owner 2026-12-20: no nudge that leads nowhere).
        paras.append(
            (
                "note",
                "Questions about this statement? Sign in at "
                f"{pdf.portal_address()} and use Ask the board.",
            )
        )
    elif not past_due_amount and (profile.letter_contact.strip() or pdf.board_contact()):
        # else in the box
        contact = profile.letter_contact.strip() or pdf.board_contact()
        paras.append(("note", f"Questions about this statement? Contact {pdf.plain(contact)}."))

    if mailed and paperless is None and not certified:
        # A statement printed to mail: "Prefer to get these by email?"
        # (owner 2026-12-02). Never on the emailed one.
        # D-PAPERFEE: a statement that carries the board's paper fee says so
        # in the box (``paper_fee``: comms.paper_fee.letter_words).
        # One QR code per statement (owner 2026-12-20): the box has none when
        # the statement carries its Pay online code; worded for this home
        # (no account: ask the board for email, no sign-in needed).
        # A former owner's statement is worded for no single home (the
        # current owners' sign-ins say nothing about the seller).
        current = account == current_account_id(lot.pk)
        paras += pdf.prefer_email_box(
            "statement", paper_fee, lot=lot if current else None, qr=qr is None
        )

    # 5. Account activity.
    notes = moved_notes(entries)
    online = owner_entry_text(entries)

    def activity_from(day: datetime.date | None) -> list:
        """The account's activity; from ``day`` on, with what came before it in
        the balance brought forward (None: everything on this statement)."""
        brought = forward + sum(e.amount_cents for e in entries if day and e.posted_on < day)
        shown = [e for e in entries if not day or e.posted_on >= day]
        rows = [
            ("subheading", "Account activity"),
            (
                "note",
                "Charges add to what you owe; payments and credits take it down. Balance is the "
                "total after each line (a minus sign is a credit).",
            ),
        ]
        if day:
            older = f"This shows activity since {_long(day)}. Ask the board for anything older."
            rows.append(("note", older))
        rows.append(
            ("rowhead", _g(_ACTIVITY, "Date", "What happened", "Charges", "Payments", "Balance"))
        )
        start = day or owner_since or (entries[0].posted_on if entries else as_of)
        rows.append(
            (
                "row",
                _g(
                    _ACTIVITY,
                    "",
                    f"Balance brought forward on {_short(start)}",
                    "",
                    "",
                    format_cents(brought),
                ),
            )
        )
        running = brought
        for e in shown:
            running += e.amount_cents
            charge = format_cents(e.amount_cents) if e.amount_cents > 0 else ""
            payment = format_cents(-e.amount_cents) if e.amount_cents < 0 else ""
            rows += _rows(
                "row",
                _ACTIVITY,
                _short(e.posted_on),
                _activity_text(e, online),
                charge,
                payment,
                format_cents(running),
            )
            if e.pk in notes:
                note = notes[e.pk]
                rows += _rows(
                    "row", _WHOLE, "", f"Note: this line was {note[:1].lower()}{note[1:]}."
                )
        if not shown:
            rows.append(("row", _g(_WHOLE, "", "No activity in this period.")))
        return rows

    # 6. The tear-off slip, at the foot of the last page: for mailing a
    # check, so none while checks are not accepted (owner, 2026-12-01), and
    # small, titled "Paying by check?" (owner 2026-12-04).
    due_label = "Past due:" if amount and past_due_since and not plan_words else "Amount due:"
    slip = [
        ("bottom", ""),
        ("cut", ""),
        ("rowhead", _g(_SLIP, slip_head, "Account number:", account_number)),
        ("row", _g(_SLIP, names, due_label, format_cents(amount))),
        ("row", _g(_SLIP, street, "Amount enclosed:", "$__________")),
        *_rows("row", [(pdf.FLEX, "<")], f"Send this slip with your check to: {', '.join(remit)}"),
    ]
    if not checks:
        slip = []
    if stamped and mailed:
        return _on_own_page(
            paras[:after_box],
            paras[after_box:how_to_pay],
            paras[how_to_pay:],
            activity_from,
            slip,
            None if only_repeats else entries,
            as_of,
        ), balance
    # One page when it fits; otherwise page 1 keeps the summary, how to pay
    # and the slip, and the activity follows on its own page(s).
    activity = activity_from(None)
    whole = [*paras, *activity, *slip]
    if pdf.page_count(whole, margin=STATEMENT_MARGIN) == 1:
        return whole, balance
    note = ("note", "Your account activity is on the next page.")
    return [*paras, note, *slip, ("pagebreak", ""), *activity], balance


def _on_own_page(summary, made_of, pay, activity_from, slip, entries, as_of) -> list:
    """A mailed statement that starts on its own first page (D-ONE-SHEET), on as
    few pages as it takes. Nobody looks at these before they go (owner
    2026-12-23), so the layout decides by itself: the last twelve months of
    activity, or fewer (never under six) when that saves a page; what is still
    owed from before is always listed. Over one page, the amount due and how to
    pay stay on the first and the tables follow. ``entries``: None when the
    activity itself says what the amount is made of (it is never shortened then)."""
    best = None
    for months in (12, 9, 6) if entries else (0,):
        first = as_of.replace(day=1)
        for _ in range(max(months - 1, 0)):
            first = (first - datetime.timedelta(days=1)).replace(day=1)
        cut = first if months and any(e.posted_on < first for e in entries) else None
        activity = activity_from(cut)
        order = [*summary, *made_of, *pay, *activity, *slip]
        pages = _pages(order)
        if pages > 1:
            tables = [*made_of, *activity]
            order = [*summary, *pay, *tables]
            if slip:
                order = [*summary, *pay, *slip, ("pagebreak", ""), *tables]
            pages = _pages(order)
        if best is None or pages < best[0]:
            best = (pages, order)
        if pages == 1:
            break
    return best[1]


def _pages(paragraphs: list) -> int:
    return pdf.part_pages(("flow", paragraphs, STATEMENT_MARGIN))


def _account_owners(account_id, lot: Lot) -> tuple[str, str]:
    """The owners of one ownership account (the sellers, once the home has
    sold) and the home's address, for a resale certificate's Attachment A."""
    from community.services import home_mailing_address
    from ledger.disbursements import payee_owners

    with system_access("resale: the account's owners"):
        account = Account.objects.filter(pk=account_id).first()
        people = payee_owners(account) if account is not None else []
    names = " & ".join(p.display_name for p in people) or "The Owner"
    return names, home_mailing_address(lot)


def _statement_letterhead(profile) -> list[tuple[str, str]]:
    return pdf.letterhead()


def _yearly_takes(lot_id: int, account) -> set[int]:
    """The charges the home's yearly automatic payment takes (``autopay.yearly_collects``)."""
    from payments.autopay import yearly_collects

    return yearly_collects(lot_id, account)


def _past_due(lot: Lot, on=None) -> int:
    """Past due on the current owners' account (their letters are about
    their own account only)."""
    from ledger.accounts import CURRENT
    from ledger.services import past_due

    return past_due(lot.pk, on, account=CURRENT)


def _values(lot: Lot, past_due_cents: int) -> dict[str, str]:
    """Placeholder values. ``{amount}`` is always the amount past due, never
    the whole balance: charges not yet due are not a delinquency
    (D33-acctfix-4). The attached statement shows the full balance under
    "Pay this amount"."""
    profile = CommunityProfile.get()
    names, salutation, _address, account_number = _recipients(lot)
    days = rule("collections.notice_days") or 10
    return {
        "owner_names": names,
        "salutation": salutation,
        "amount": format_cents(max(past_due_cents, 0)),
        "days": _days_text(int(days)),
        "date": timezone.localdate().strftime("%B %-d, %Y"),
        "account_number": account_number,
        "address": lot.legal_label,
        "contact": pdf.letter_contact(profile),
        "association": profile.legal_name,
    }


def statement_document(
    lot: Lot,
    *,
    since=None,
    as_of=None,
    mailed: bool = False,
    account: int | None = None,
    mode: str = OWNER_STATEMENT,
) -> list:
    """The owner's account statement as laid-out paragraphs: the one
    document behind ``statement_pdf`` (downloaded, emailed, mailed) and the
    account attached to the resale certificate (0.89.0, owner 2026-12-09:
    "it should be the same document"). ``mailed``: printed to go by post
    (the prefer-email box, and the window layout). A copy that is not mailed
    (emailed, downloaded, attached) is plain, with no window gap (D180),
    unless the caller chose a layout. ``as_of``: the statement's date
    (today by default)."""
    with pdf.default_layout(pdf.WINDOW if mailed else pdf.PLAIN):
        paras, _balance = statement_paragraphs(
            lot, since=since, as_of=as_of, mailed=mailed, account=account, mode=mode
        )
    return paras


def statement_pdf(lot: Lot, *, since=None, as_of=None, mailed: bool = False) -> bytes:
    """The account statement PDF (``statement_document``, rendered)."""
    return pdf.render(
        statement_document(lot, since=since, as_of=as_of, mailed=mailed),
        title=f"Account statement {lot.legal_label}",
        margin=STATEMENT_MARGIN,
    )


def balance_questions(profile=None, *, former: bool = True) -> dict:
    """Whom a former owner asks about their old balance, and where checks go
    (Letters and certificates). Contact details only: no form (WT-010). A former owner
    can't pay online, so they read the address unless the board said no checks; a present
    one (``former=False``) while checks are accepted."""
    from payments.services import former_owner_checks

    profile = profile or CommunityProfile.get()
    return {
        "contact": (profile.letter_contact or profile.signin_help_contact or "").strip(),
        "payable_to": profile.legal_name,
        "remit_lines": [line for line in (profile.remit_to or "").splitlines() if line.strip()]
        if (former_owner_checks() if former else _checks_accepted())
        else [],
    }


def former_statement_pdf(*, name: str, lot: Lot, account_number: str, start, end, statement):
    """A former owner's statement for their own ownership period (WT-010):
    the period's entries with a running balance, the balance when they sold,
    and whom to ask. Built from ``ledger.services.period_statement``, the
    same figures My history shows; nothing from after the sale."""
    return period_statement_pdf(
        name=name,
        lot=lot,
        account_number=account_number,
        start=start,
        end=end,
        statement=statement,
        portal=True,
        former=True,
    )


def period_totals(statement) -> list[tuple[str, int]]:
    """What a period statement adds up to (0.55, for taxes and escrow):
    the charges by kind, payments received, credits and adjustments, and
    reversals (corrections and returned payments), each a total in cents,
    in a fixed order; kinds with nothing are left out. A returned payment or a corrected
    charge comes off its own kind."""
    from community.terms import term_text
    from ledger.models import EntryKind, LedgerEntry

    order = [
        (EntryKind.ASSESSMENT, term_text("Monthly {term}s")),
        (EntryKind.SPECIAL_ASSESSMENT, "Special assessment installments"),
        (EntryKind.LATE_FEE, "Late fees"),
        (EntryKind.INTEREST, "Interest on overdue balances"),
        (EntryKind.LEGAL_COST, "Collection costs and attorney fees"),
        (EntryKind.RESALE_FEE, "Resale certificate fees"),
        (EntryKind.OTHER_CHARGE, "Other charges"),
        (EntryKind.REFUND, "Payments refunded to you"),
        (EntryKind.PAYMENT, "Payments received"),
        (EntryKind.CREDIT, "Credits and adjustments"),
        (EntryKind.REVERSAL, "Reversals (corrections and returned payments)"),
    ]
    with system_access("period statement: what a reversal reverses"):
        undone = dict(
            LedgerEntry.objects.filter(
                pk__in=[e.reverses_id for e in statement.entries if e.reverses_id]
            ).values_list("pk", "kind")
        )
    sums: dict[str, int] = {}
    for e in statement.entries:
        kind = undone.get(e.reverses_id, e.kind)
        sums[kind] = sums.get(kind, 0) + e.amount_cents
    out = [(label, sums.pop(kind)) for kind, label in order if sums.get(kind)]
    rest = sum(sums.values())
    if rest:
        out.append(("Other entries", rest))
    return out


_TOTAL = [(pdf.FLEX, "<"), _M]


def period_statement_pdf(**kwargs) -> bytes:
    """An account statement for a period as a PDF (``period_statement_paragraphs``)."""
    lot = kwargs["lot"]
    return pdf.render(
        period_statement_paragraphs(**kwargs),
        title=f"Account statement {lot.legal_label}",
        margin=STATEMENT_MARGIN,
    )


@dataclass(frozen=True)
class Mailed:
    """A statement that goes in the mail by itself (#538): whom it is addressed
    to, what is due (None: it says nothing of it, a yearly summary) and the lines
    on how to pay."""

    names: str
    address: str
    due: int | None = None
    due_on: datetime.date | None = None  # the day that amount is of
    pay: tuple = ()
    qr: pdf.QrBlock | None = None  # the statement's one code, over the ``pay`` lines
    side: tuple = ()
    paper_fee: tuple = ()
    current: bool = True  # the home's owners today: their email box fits the home
    account: str = ""  # the account number, for the email the small box starts
    certified: bool = False  # goes by mail whatever they choose: it never asks (#553)


def _small_box(mailed: Mailed, lot: Lot):
    """The "Go paperless" box beside the address, as on a batch's statement
    (owner 2026-12-23); None where it isn't drawn: then the full box goes below."""
    if pdf.current_layout() != pdf.STAMPED or mailed.certified:
        return None
    return pdf.paperless_box(
        "statement", lot=lot, account=mailed.account, ask_board=not mailed.current
    )


def _mailed_top(title: str, lot: Lot, mailed: Mailed, *side) -> list:
    """The top of such a statement, in the layout in use."""
    stamped = pdf.current_layout() == pdf.STAMPED
    return pdf.letter_top(
        paperless=_small_box(mailed, lot),
        recipient=[
            pdf.plain(mailed.names),
            *[pdf.plain(x.strip()) for x in mailed.address.splitlines() if x.strip()],
        ],
        above=[
            ("title", title),
            *([] if stamped else [("space", ""), ("gap", ""), ("gap", "")]),
        ],
        side=[*side, f"Home **{pdf.plain(_one_line(lot.legal_label))}**", *mailed.side],
        later=f"{title} | {_one_line(lot.street_address)}",
    )


def _mailed_box(mailed: Mailed, lot: Lot) -> list:
    """The paper fee and, unless the small box is by the address, the full one."""
    if mailed.certified or _small_box(mailed, lot) is not None:
        fee = pdf.plain(" ".join(mailed.paper_fee))
        return [("note", f"**{fee}**")] if fee else []
    qr = mailed.current and mailed.qr is None  # one code per statement
    return pdf.prefer_email_box(
        "statement", mailed.paper_fee, lot=lot if mailed.current else None, qr=qr
    )


def _mailed_summary(mailed: Mailed, lot: Lot) -> list:
    """The amount due and how to pay, on the first page."""
    from payments import opening_hold

    due = mailed.due or 0
    nothing = opening_hold.nothing_to_pay(lot.pk)
    if due > 0:
        words = f"Amount due: {format_cents(due)}"
    elif due < 0:
        words = f"You have a credit of {format_cents(-due)}. {nothing}."
    elif opening_hold.balance_unknown(lot.pk):  # the note above says what is missing
        words = f"{nothing}."
    else:
        words = f"{nothing}. Thank you."
    return [
        ("gap", ""),
        ("box_start", ""),
        ("big", words),
        *([("normal", f"As of **{_long(mailed.due_on)}**")] if mailed.due_on else []),
        ("box_end", ""),
        ("subheading", "How to pay"),
        *([("qr", mailed.qr)] if mailed.qr is not None else []),
        *[("note", line) for line in mailed.pay],
        *_mailed_box(mailed, lot),
    ]


def pay_lines(account_number: str, *, qr: bool = False) -> tuple:
    """How to pay a current account, for a statement mailed by itself (``qr``: its
    code already says how to pay online)."""
    from payments.services import check_lead, online_payments_enabled

    profile = CommunityProfile.get()
    online = online_payments_enabled()
    say = not qr and (online or not _checks_accepted())
    lines = [_no_check_how_to_pay(profile)] if say else []
    if _checks_accepted():
        ask = balance_questions(profile, former=False)
        where = ", ".join(line.strip() for line in ask["remit_lines"]) or profile.legal_name
        lines.append(
            f"{check_lead(online)}Make it payable to **{pdf.plain(ask['payable_to'])}**, write "
            f"account **{pdf.plain(account_number)}** on it and mail it to {pdf.plain(where)}."
        )
    contact = profile.letter_contact.strip() or pdf.board_contact()
    ask = f" Questions about this statement? Contact {pdf.plain(contact)}." if contact else ""
    return (*lines, f"If you have already paid, thank you.{ask}")


def _with_last_rows(activity: list, balance: list) -> list:
    """The activity table and the balance under it, for a statement that is posted by
    itself: the last lines of the table stay on the balance's page, so that page is never
    all but empty (the check before posting refuses one, #553)."""
    if pdf.current_layout() != pdf.STAMPED:
        return [*activity, *balance]
    rows = [i for i, (style, _p) in enumerate(activity) if style == "row"]
    at = next(i for i, (style, _p) in enumerate(activity) if style == "subheading")
    if len(rows) >= 2 * KEPT_ROWS:  # else all of it: a table isn't left as a line or two
        at = next(i for i in reversed(rows[: 1 - KEPT_ROWS]) if activity[i][1][0] != " ")
    return [*activity[:at], ("keep", ""), *activity[at:], *balance, ("keep_end", "")]


KEPT_ROWS = 3


def period_statement_paragraphs(
    *,
    name: str,
    lot: Lot,
    account_number: str,
    start,
    end,
    statement,
    totals: bool = False,
    note: str = "",
    heading: str = "",
    portal: bool = False,
    former: bool = False,
    mailed: Mailed | None = None,
) -> list:
    """An account statement for a period: the balance brought forward, the
    period's entries with a running balance, the balance at its end and whom
    to ask (``portal``: the copy downloaded from the portal names Ask the
    board, never a phone number). With ``totals`` (owner statements for a chosen period or year,
    0.55) a summary of the period comes first: charges by kind, payments,
    credits and reversals. ``statement`` is an ``OwnerStatement`` already
    limited to the reader's own account and period. ``mailed``: the copy that
    goes in the mail by itself, addressed, with the amount due and how to pay.
    ``former``: of an account its owner has sold."""
    profile = CommunityProfile.get()
    title = heading or f"Account statement for {_short(start)} to {_short(end)}"
    if mailed is not None:
        number = f"Account number **{pdf.plain(account_number)}**"
        paras: list = _mailed_top(title, lot, mailed, number)
    else:
        paras = [*_statement_letterhead(profile), ("gap", ""), ("title", title)]
        if name:
            paras.append(("normal", f"**{pdf.plain(name)}**"))
        paras += [
            (
                "normal",
                f"Account number **{pdf.plain(account_number)}**     "
                f"Home **{pdf.plain(_one_line(lot.legal_label))}**",
            ),
        ]
    if note:
        paras.append(("note", pdf.plain(note)))
    from payments import opening_hold

    if opening_hold.balance_unknown(lot.pk):
        paras.append(("note", f"**{pdf.plain(opening_hold.STATEMENT_NOTE)}**"))
    if mailed is not None:
        paras += _mailed_summary(mailed, lot)
    if totals:
        paras += [
            ("gap", ""),
            ("subheading", "Summary for the period"),
            ("rowhead", _g(_TOTAL, "", "Amount")),
            (
                "row",
                _g(_TOTAL, f"Balance on {_short(start)}", format_cents(statement.brought_forward)),
            ),
        ]
        for label, cents in period_totals(statement):
            shown = format_cents(-cents) if cents < 0 else format_cents(cents)
            label = f"{label} (taken off)" if cents < 0 else f"{label} (added)"
            paras.append(("row", _g(_TOTAL, label, shown)))
        paras += [
            (
                "rowhead",
                _g(_TOTAL, f"Balance on {_short(end)}", format_cents(statement.balance)),
            ),
            (
                "note",
                "A balance below zero is a credit. Payments received counts every payment "
                "recorded in the period; a returned payment shows under reversals.",
            ),
        ]
    activity: list = [
        ("gap", ""),
        ("subheading", "Account activity"),
        (
            "note",
            "Charges add to what you owe; payments and credits take it down. Balance is the "
            "total after each line (a minus sign is a credit).",
        ),
        ("rowhead", _g(_ACTIVITY, "Date", "What happened", "Charges", "Payments", "Balance")),
        (
            "row",
            _g(
                _ACTIVITY,
                "",
                f"Balance brought forward on {_short(start)}",
                "",
                "",
                format_cents(statement.brought_forward),
            ),
        ),
    ]
    from ledger.services import owner_entry_text

    online = owner_entry_text(statement.entries)
    running = statement.brought_forward
    for e in statement.entries:
        running += e.amount_cents
        activity += _rows(
            "row",
            _ACTIVITY,
            _short(e.posted_on),
            _activity_text(e, online),
            format_cents(e.amount_cents) if e.amount_cents > 0 else "",
            format_cents(-e.amount_cents) if e.amount_cents < 0 else "",
            format_cents(running),
        )
    if not statement.entries:
        activity.append(("row", _g(_WHOLE, "", "No activity in this period.")))
    paras += _with_last_rows(
        activity, [("gap", ""), ("normal", f"**Balance: {format_cents(statement.balance)}**")]
    )
    if mailed is not None:  # whom to ask and how to pay are on the first page
        return paras
    from payments.services import check_lead, online_payments_enabled

    ask = balance_questions(profile, former=former)
    if portal:
        # The copy downloaded from the portal: no phone number (owner
        # 2026-12-03); questions go to Ask the board.
        paras.append(
            (
                "normal",
                "Questions about this balance? Sign in at "
                f"{pdf.portal_address()} and use Ask the board.",
            )
        )
    elif ask["contact"]:
        paras.append(("normal", f"Questions about this balance? {pdf.plain(ask['contact'])}"))
    if ask["remit_lines"]:
        paras.append(
            (
                "normal",
                check_lead(online_payments_enabled())
                + f"Make it payable to {pdf.plain(ask['payable_to'])} and mail "
                "it to " + pdf.plain(", ".join(line.strip() for line in ask["remit_lines"])) + ".",
            )
        )
    return paras


_SUMMARY_LIST = [(12, "<"), (pdf.FLEX, "<"), _M]
_SUMMARY_TEXT = [(12, "<"), (pdf.FLEX, "<"), (24, "<")]


def _summary_era_heading(summary, era) -> list:
    """The era's heading: whose time and its dates; the board's copy names
    the owners on the account and marks a sale in the year."""
    if summary.board:
        marks = []
        if era.starts_in_year:
            marks.append(f"bought {_short(era.opened_on)}")
        if era.ends_in_year:
            marks.append(f"sold {_short(era.closed_on)}")
        what = f"Account {era.account.number}"
        if era.owners:
            what += f": {era.owners}"
        if marks:
            what += f" ({', '.join(marks)})"
        return [("subheading", pdf.plain(f"{what}, {era.label}"))]
    return [("subheading", pdf.plain(f"Your time as owner: {era.label}"))]


def _summary_money(era) -> list:
    paras = [
        ("rowhead", _g(_TOTAL, "", "Amount")),
        ("row", _g(_TOTAL, f"Balance on {_short(era.start)}", format_cents(era.opening_balance))),
    ]
    for label, cents in era.totals:
        shown = format_cents(-cents) if cents < 0 else format_cents(cents)
        label = f"{label} (taken off)" if cents < 0 else f"{label} (added)"
        paras.append(("row", _g(_TOTAL, label, shown)))
    paras.append(
        ("rowhead", _g(_TOTAL, f"Balance on {_short(era.end)}", format_cents(era.closing_balance)))
    )
    if era.other_charges:
        paras += [("gap", ""), ("rowhead", _g(_SUMMARY_LIST, "Date", "Other charge", "Amount"))]
        for e in era.other_charges:
            # The description carries the citation it was charged under.
            paras += _rows(
                "row",
                _SUMMARY_LIST,
                _short(e.posted_on),
                _one_line(e.description),
                format_cents(e.amount_cents),
            )
    if era.plans:
        paras += [("gap", ""), ("rowhead", _g(_SUMMARY_LIST, "Since", "Payment plan", "Total"))]
        for p in era.plans:
            text = f"{p['status']}; {p['due_in_era']} installment(s) due in this time"
            if p["citation"]:
                text += f" ({p['citation']})"
            paras += _rows(
                "row",
                _SUMMARY_LIST,
                _short(p["plan"].start_on),
                _one_line(text),
                format_cents(p["total_cents"]),
            )
    return paras


def _summary_records(summary) -> list:
    paras: list = [("gap", ""), ("subheading", "Architectural requests")]
    if summary.arc:
        paras.append(("rowhead", _g(_SUMMARY_TEXT, "Submitted", "Request", "Now")))
        for a in summary.arc:
            paras += _rows(
                "row",
                _SUMMARY_TEXT,
                _short(a["submitted"]) if a["submitted"] else "earlier",
                _one_line(a["title"]),
                a["state"],
            )
            for d in a["decisions"]:
                what = ("Appeal: " if d["appeal"] else "Decision: ") + d["outcome"]
                if d["citation"]:
                    what += f" ({d['citation']})"
                paras += _rows("row", _SUMMARY_TEXT, _short(d["on"]), _one_line(what), "")
    else:
        paras.append(("note", "None in this time."))
    paras += [("gap", ""), ("subheading", "Violations opened or closed")]
    if summary.violations:
        paras.append(("rowhead", _g(_SUMMARY_TEXT, "Opened", "Violation", "Closed")))
        for v in summary.violations:
            paras += _rows(
                "row",
                _SUMMARY_TEXT,
                _short(v["opened"]) if v["opened"] else "earlier",
                _one_line(f"{v['category']}: {v['state']}"),
                _short(v["closed"]) if v["closed"] else "",
            )
    else:
        paras.append(("note", "None in this time."))
    paras += [("gap", ""), ("subheading", "Documents for the home")]
    if summary.documents:
        paras.append(("rowhead", _g(_SUMMARY_TEXT, "Added", "Document", "")))
        for d in summary.documents:
            paras += _rows(
                "row",
                _SUMMARY_TEXT,
                _short(d["added"]),
                _one_line(d["title"]),
                "Goes with the home" if d["goes_with_home"] else "",
            )
    else:
        paras.append(("note", "None in this time."))
    return paras


def yearly_summary_paragraphs(summary, *, name: str = "", mailed: Mailed | None = None) -> list:
    """The yearly summary (D202) as laid-out paragraphs: the letterhead, then
    for each era its balances, totals by kind, other charges with their
    citations and payment plans; then the year's requests, violations and
    documents. ``summary`` is a ``ledger.yearly_summary.Summary`` already
    limited to what the reader may see."""
    profile = CommunityProfile.get()
    lot = summary.lot
    title = f"Yearly summary for {summary.year}"
    if mailed is not None:  # goes in the mail by itself (#538)
        paras: list = _mailed_top(title, lot, mailed)
    else:
        paras = [*_statement_letterhead(profile), ("gap", ""), ("title", title)]
        if name:
            paras.append(("normal", f"**{pdf.plain(name)}**"))
        paras.append(("normal", f"Home **{pdf.plain(_one_line(lot.legal_label))}**"))
    if summary.board:
        paras.append(
            (
                "note",
                "The whole year for the home, every ownership account marked with its owners "
                "and dates. Each owner sees only their own time.",
            )
        )
    else:
        paras.append(("note", "Only your own time as owner in this year."))
    if summary.empty:
        paras += [("gap", ""), ("normal", "No ownership of this home in this year.")]
        return paras
    for era in summary.eras:
        paras += [("gap", ""), *_summary_era_heading(summary, era), *_summary_money(era)]
    paras.append(
        (
            "note",
            "A balance below zero is a credit. Each other charge shows the rule it was "
            "charged under, as recorded when it was charged.",
        )
    )
    paras += _summary_records(summary)
    paras += [
        ("gap", ""),
        (
            "normal",
            f"Questions? Sign in at {pdf.portal_address()} and use Ask the board.",
        ),
    ]
    if mailed is not None:
        paras += _mailed_box(mailed, lot)
    return paras


def yearly_summary_pdf(summary, *, name: str = "") -> bytes:
    return pdf.render(
        yearly_summary_paragraphs(summary, name=name),
        title=f"Yearly summary {summary.year} {summary.lot.legal_label}",
        margin=STATEMENT_MARGIN,
    )


def notice_pdf(lot: Lot, kind: str) -> bytes:
    """A delinquency notice with the account statement attached (page 2)."""
    if kind not in (LetterKind.FIRST, LetterKind.SECOND, LetterKind.FINAL):
        raise ValueError("Unknown notice.")
    from ledger import go_live
    from ledger.accounts import CURRENT

    profile = CommunityProfile.get()
    # The statement behind the letter never sits in the window: plain (D180).
    with pdf.plain_layout():
        statement, _balance = statement_paragraphs(lot)
    values = _values(lot, go_live.amount_to_ask(lot.pk, account=CURRENT))
    tpl = template(kind)
    names, salutation, address, _account = _recipients(lot)
    letter = pdf.letter_opening(
        recipient=[pdf.plain(names), *[pdf.plain(x) for x in address.splitlines() if x.strip()]],
        date=timezone.localdate(),
        before_subject=["CERTIFIED AND REGULAR MAIL"] if tpl.certified else [],
        subject=f"RE: {fill(tpl.subject, values)}" if tpl.subject else "",
        salutation=f"Dear {salutation}:",
    )
    letter += pdf.paragraphs(fill(tpl.body, values))
    letter += pdf.letter_closing(
        list((profile.letter_signature or "").splitlines())
        or [profile.legal_name, "Board of Directors"]
    )
    # Mailed first-class whatever the owner chose (D153): no box.
    letter += pdf.prefer_email_box("delinquency_notice")
    return pdf.render(
        [*letter, ("pagebreak", ""), *statement],
        title=f"{tpl.get_kind_display()} {lot.legal_label}",
        margin=STATEMENT_MARGIN,
    )


# --- Payment plan agreement letter (D76) --------------------------------------------------


def _plan_recipients(plan) -> tuple[str, str, str, str]:
    """``_recipients`` for the account the plan is on: after a sale the sellers and
    the address they gave, never the buyers (#394)."""
    from community.services import former_owner_address
    from ledger.accounts import current_account_id
    from ledger.disbursements import payee_owners

    lot, account = plan.lot, plan.account
    if account is None or account.pk == current_account_id(lot.pk):
        return _recipients(lot)
    with system_access("payment plan letter: the plan's account"):
        people = payee_owners(account)
        address = next((a for p in people if (a := former_owner_address(p, lot))), "")
    names = " & ".join(p.display_name for p in people) or "The former owner"
    return names, people[0].display_name if people else "former owner", address, account.number


def payment_plan_pdf(plan) -> bytes:
    """The agreement letter for a payment plan: the letterhead, the owners,
    the amount the plan covers, the schedule, what happens to late fees and
    when the plan defaults, and a line to sign and return. The caller checks
    who may download it (ledger/payment_plan_views.py)."""
    from ledger import payment_plans

    profile = CommunityProfile.get()
    lot = plan.lot
    names, salutation, address, account = _plan_recipients(plan)
    facts = payment_plans.agreement_values(plan)
    letter = pdf.letter_opening(
        recipient=[pdf.plain(names), *[pdf.plain(x) for x in address.splitlines() if x.strip()]],
        date=timezone.localdate(),
        subject=f"RE: Payment plan agreement, {lot.legal_label}, account {account}",
        salutation=f"Dear {salutation}:",
    )
    letter += [
        (
            "para",
            f"This letter sets out the payment plan for the {format_cents(plan.total_cents)} "
            f"that was open on your account on {_long(plan.start_on)}. Please pay these "
            "installments on or before their due dates, in addition to each new monthly "
            + official_text("{term}")  # an agreement: the official title (D-EVERYDAY-TERM)
            + " as it falls due:",
        ),
    ]
    for row in facts["schedule"]:
        inst = row["installment"]
        letter.append(
            (
                "normal",
                f"    {inst.number}.  {_long(inst.due_on)}    {format_cents(inst.amount_cents)}",
            )
        )
    letter.append(("space", ""))
    if plan.suspend_late_fees:
        letter.append(
            ("para", "While you keep to this plan, no late fees are charged on your account.")
        )
    letter += [
        (
            "para",
            f"An installment not paid within {plan.grace_days} days of its due date is missed. If "
            f"it is still unpaid {plan.default_days} days after its due date, the plan ends and "
            "the association's normal collection steps resume. The association's lien for the "
            "unpaid amounts stays in place until they are paid.",
        ),
    ]
    if plan.rule_citation:
        letter += [("para", f"Authority: {plan.rule_citation}.")]
    letter += [
        (
            "para",
            "You can also record your agreement on My account at "
            f"{pdf.portal_address()}. If you "
            "have questions, please contact us.",
        ),
    ]
    signature = list((profile.letter_signature or "").splitlines())
    letter += pdf.letter_closing(signature or [profile.legal_name, "Board of Directors"])
    letter += pdf.prefer_email_box("payment_plan")  # to sign and return: no box
    letter += [
        ("gap", ""),
        ("gap", ""),
        ("normal", "Agreed:  ______________________________    Date: ______________"),
        ("normal", f"         {names}"),
    ]
    return pdf.render(
        letter,
        title=f"Payment plan {lot.legal_label}",
        margin=STATEMENT_MARGIN,
    )


# --- Resale certificate wording (68 Pa.C.S. § 5407; 0.89.0, owner 2026-12-09) ----------------
#
# Every word of the certificate and its attachments' titles is here, so counsel's edits
# are a one-file change. The facts come from ``ledger.resale.facts`` (data with its
# citation); nothing here looks anything up. Items 1 to 17 follow § 5407(a) in its order
# (docs/reference/pa-68-5407.txt); RESALE_ITEMS pairs each number with a phrase both the
# statute and the certificate use (a test compares them).

RESALE_TITLE = "HOMEOWNER ASSOCIATION RESALE CERTIFICATE"
RESALE_ITEMS = (
    (1, "right of first refusal"),
    (2, "monthly common expense assessment"),
    (3, "other fees"),
    (4, "capital expenditures"),
    (5, "reserves for capital expenditures"),
    (6, "income and expense statement"),
    (7, "operating budget"),
    (8, "judgments against the association"),
    (9, "insurance coverage"),
    (10, "limited common elements"),
    (11, "governmental requirements"),
    (12, "leasehold estate"),
    (13, "cumulative voting"),
    (14, "terminate the planned community"),
    (15, "master association"),
    (16, "time-share estates"),
    (17, "merger or consolidation"),
)
RESALE_ATTACHMENTS = {
    "A": "Account statement",
    "B": "Balance sheet and income and expense statement",
    "B-cash": "Cash position by fund",  # item 6 itself says none exist (owner 2026-12-10)
    "C": "Current operating budget",
    "D": "Insurance coverage",
    "E": "Accompanying documents",
}
_VOTING = {
    "neither": "The Declaration provides for neither cumulative voting nor class voting",
    "cumulative": "The Declaration provides for cumulative voting",
    "class": "The Declaration provides for class voting",
    "both": "The Declaration provides for cumulative voting and class voting",
}
_MASTER = {
    "no": "The planned community is not a master association, is not part of a master "
    "association and could not become a master association or part of one",
    "is_master": "The planned community is a master association",
    "part_of": "The planned community is part of a master association",
    "could": "The planned community could become a master association or part of a master "
    "association",
}


def _rb(text) -> str:
    """A value filled in from the portal, in bold (pdf ``**`` markers)."""
    return f"**{pdf.plain(str(text))}**"


def _stated(text: str, none: str = "None") -> str:
    return _rb(text) if (text or "").strip() else _rb(none)


def _unanswered(what: str) -> str:
    """A draft's missing answer (Issue is refused until it is given)."""
    return _rb(f"[not yet answered: {what}]")


def _known(answer: str | None, details: str, what: str) -> str:
    if answer is None:
        return _unanswered(what)
    if answer == "none_known":
        return _rb("None known")
    return _rb(details) if details else _unanswered(what)


# D205: the coverage lines item 9 names first (the limits a buyer's lender
# asks about); the rest are on Attachment D.
ITEM9_LINES = ("gl_occurrence", "gl_aggregate", "do_claim", "fidelity", "property_blanket")


def _policy_line(p: dict) -> str:
    term = f"{_short(p['starts_on'])} to {_short(p['ends_on'])}"
    named = [x for k in ITEM9_LINES for x in p.get("lines") or [] if x["kind"] == k and x["limit"]]
    if named:
        limits = ", ".join(f"{x['name']} {x['limit']}" for x in named)
        return f"{p['kind']} with {p['carrier']}: {limits}, {term}"
    limits = f"{format_cents(p['coverage_cents'])} per occurrence"
    if p.get("aggregate_cents"):
        limits += f", {format_cents(p['aggregate_cents'])} aggregate"
    return f"{p['kind']} with {p['carrier']}, {limits}, {term}"


def _correction_lines(f) -> list[tuple[str, str]]:
    """D-RESALE-CORRECT (owner 2026-12-13): a corrected certificate says so
    at its top: which certificate it replaces, what was corrected, and that
    the purchaser's five days under § 5407(d) start again when it is
    provided."""
    c = getattr(f, "correction", None)
    if not c:
        return []
    from django.utils.timezone import localtime

    before = localtime(c["supersedes_at"]).date()
    return [
        ("gap", ""),
        (
            "form_note",
            f"Corrected certificate (certificate {c['number']} for this request). It corrects "
            f"and replaces the certificate issued on {_long(before)}, which no longer applies. "
            f"What was corrected: {_rb(c['reason'].rstrip('. '))}. The purchaser's five days under "
            "68 Pa.C.S. § 5407(d) start again when this corrected certificate is provided.",
        ),
    ]


def _reserves_text(f) -> str:
    """Item 5's reserve figure: the reserve fund balance, with what the
    operating account holds for it until the annual transfer (finance review
    F3, owner chose 2026-12-16)."""
    if f.reserve_cents is None:
        return _unanswered("no reserve balance is recorded")
    held = f.reserve_held_cents
    return (
        _rb(format_cents(f.reserve_cents))
        + (
            f" (the reserve fund balance, of which {_rb(format_cents(held))} is held in the "
            "operating account until the annual transfer)"
            if held > 0
            else ""
        )
        + f" ({f.reserve_source})"
    )


def resale_certificate_blocks(f) -> list[list]:
    """The certificate as blocks, each kept whole on a page where it fits:
    its top, each numbered item, the additional information, the
    accompanying documents, the notice and the signature block."""
    years = "; ".join(
        f"fiscal year {fy}: "
        + ("; ".join(f"{label} {format_cents(cents)}" for label, cents in items) or "None")
        for fy, items in f.capital
    )
    reserves = _reserves_text(f)
    item2 = (
        "2. The regular monthly common expense assessment of the Unit is "
        + (_rb(format_cents(f.dues_cents)) if f.dues_cents else _rb("not set"))
        + f", payable in {_rb('monthly')} installments, due on or before day {_rb(f.due_day)} of "
        "each month" + (f" ({_rb(f.dues_citation)})" if f.dues_citation else "")
    )
    if f.dues_change:
        item2 += f"; from {_rb(f.dues_change['month'].strftime('%B %Y'))} it is " + _rb(
            format_cents(f.dues_change["amount_cents"])
        )
        if f.dues_change.get("citation"):
            item2 += f" ({_rb(f.dues_change['citation'])})"
    item2 += (
        ". Unpaid common expense or special assessments currently due and payable from the "
        "selling unit owner: "
        + (
            _rb(
                f"{format_cents(f.unpaid_cents)}, per the attached account statement (Attachment A)"
            )
            if f.unpaid_cents
            else _rb("None")
        )
        + ". Surplus fund credits to be applied with regard to the Unit pursuant to section 5313: "
        + (_rb(format_cents(f.surplus_cents)) if f.surplus_cents else _rb("None"))
        + "."
    )
    if f.statements_label:
        item6 = (
            "6. The most recent regularly prepared balance sheet and income and expense statement "
            f"of the Association ({_rb(f.statements_label)}, from the books) is attached as "
            "Attachment B."
        )
    else:
        item6 = (
            "6. "
            + _rb(
                "No regularly prepared balance sheet or income and expense statement is "
                f"available; the Association's cash position as of {_long(f.cash_as_of)} is "
                "attached as Attachment B"
            )
            + "."
        )
    item7 = (
        f"7. The current operating budget of the Association ({_rb(f.budget)}) is attached as "
        "Attachment C."
        if f.budget is not None
        else "7. The current operating budget of the Association: "
        + _rb("no operating budget is adopted for the current fiscal year")
        + "."
    )
    item9 = (
        "9. Insurance coverage provided for the benefit of unit owners: "
        + (
            _rb("; ".join(_policy_line(p) for p in f.insurance))
            + " (summary attached as Attachment D)"
            if f.insurance
            else _rb("The Association maintains no insurance for the benefit of unit owners")
            if f.no_insurance
            else _unanswered("no current policy is recorded under Renewals")
        )
        + "."
    )
    unit_11 = (
        _unanswered("item 11 for this home")
        if not f.unit_conditions_answer
        else _rb("None known")
        if f.unit_conditions_answer == "none_known"
        else _stated(f.unit_conditions)
    )
    if f.timeshare is None:
        item16 = "16. Time-share estates: " + _unanswered("time-share estates") + "."
    elif f.timeshare == "none":
        item16 = (
            f"16. {_rb('No units')} may be owned in time-share estates, and the maximum number of "
            "time-share estates that may be created in the planned community is "
            f"{_rb('not applicable')}."
        )
    else:
        item16 = (
            f"16. {_rb('The following units')} may be owned in time-share estates: "
            f"{_stated(f.timeshare_units, '[not yet answered: which units]')}, and the maximum "
            "number of time-share estates that may be created in the planned community is "
            + (
                _rb(f.timeshare_max)
                if f.timeshare_max is not None
                else _unanswered("the maximum number")
            )
            + "."
        )
    if f.termination is None:
        item14 = _unanswered("termination agreement")
    elif f.termination == "none":
        item14 = _rb(
            "No agreement to terminate the planned community has been submitted to the unit "
            "owners for approval and remains outstanding"
        )
    else:
        item14 = _rb(
            "An agreement to terminate the planned community has been submitted to the unit "
            "owners for approval and remains outstanding: "
            + (f.termination_details or "[details not yet answered]")
        )
    if f.master is None:
        item15 = _unanswered("master association")
    else:
        item15 = _rb(
            _MASTER[f.master]
            + (f": {f.master_details}" if f.master_details and f.master != "no" else "")
        )
    if f.merger is None:
        item17 = _unanswered("merger or consolidation right")
    elif f.merger == "not_retained":
        item17 = _rb(
            "The declarant does not retain the special declarant right to cause a merger or "
            "consolidation of the planned community"
        )
    else:
        item17 = _rb(
            "The declarant retains the special declarant right to cause a merger or "
            "consolidation of the planned community. As the Declaration describes it under "
            "section 5205(13): " + (f.merger_details or "[not yet answered]")
        )
    body = [
        *pdf.letterhead(),
        ("formhead", RESALE_TITLE),
        ("gap", ""),
        (
            "form",
            "This certificate is provided pursuant to the provisions of Section 5407 of the "
            f"Pennsylvania Uniform Planned Community Act. {_rb(f.association)} (hereinafter "
            f'"Association") represents the following with respect to {_rb(f.home)} '
            f'(hereinafter "Unit"), as of {_rb(_long(f.as_of))}.',
        ),
        *_correction_lines(f),
        (
            "form",
            "1. The sale of the Unit is not subject to any right of first refusal or any other "
            "restraint on the free alienability of the Unit known to the Association unless "
            f"otherwise stated here: {_answered(f.restraints, 'item 1')}",
        ),
        ("form", item2),
        (
            "form",
            "3. No other fees are payable by unit owners to the Association except as otherwise "
            f"stated here: {_answered(f.other_fees, 'item 3')}",
        ),
        *_capital_contribution_lines(f),
        (
            "form",
            "4. Capital expenditures proposed by the Association for the current and two next "
            f"succeeding fiscal years: {_rb(years)}."
            + (f" Also stated by the board: {_rb(f.capital_typed)}." if f.capital_typed else ""),
        ),
        (
            "form",
            f"5. The Association has {reserves} in reserves for capital expenditures. Those "
            "reserves have not been designated by the Association for any specified project "
            "unless otherwise stated here: "
            + (
                _unanswered("item 5, designated reserves")
                if f.designations is None
                else "; ".join(f"{_rb(a)} for {_rb(p)}" for a, p in f.designations)
                if f.designations
                else _rb("None")
            ),
        ),
        ("form", item6),
        ("form", item7),
        (
            "form",
            "8. At present, there exist no judgments against the Association known to it, nor are "
            "there any pending suits known to the Association to which it is a party unless "
            f"otherwise stated here (with their status): {_answered(f.judgments, 'item 8')}",
        ),
        ("form", item9),
        (
            "form",
            "10. The Executive Board of the Association has no knowledge that any alterations or "
            "improvements to the Unit or to the limited common elements assigned thereto violate "
            "any provision of the Declaration unless otherwise stated here: "
            + _stated(f.alterations),
        ),
        (
            "form",
            "11. The Executive Board's knowledge of any violations of applicable governmental "
            "requirements or of the existence of any hazardous conditions pursuant to section "
            "5402(a)(27): with respect to the Unit and the limited common elements assigned to "
            f"it: {unit_11}; with respect to any other portion of the planned community, "
            "violations of governmental requirements: "
            + _known(f.gov_requirements, f.gov_requirements_details, "governmental requirements")
            + "; hazardous conditions: "
            + _known(f.hazardous, f.hazardous_details, "hazardous conditions")
            + ".",
        ),
        (
            "form",
            "12. No leasehold estate affects the planned community unless otherwise stated here "
            "(with its remaining term and the provisions governing any extension or renewal): "
            + _answered(f.leaseholds, "item 12"),
        ),
        (
            "form",
            "13. Cumulative voting or class voting: "
            + (_rb(_VOTING[f.voting]) if f.voting else _unanswered("voting"))
            + ".",
        ),
        ("form", f"14. {item14}."),
        ("form", f"15. {item15}."),
        ("form", item16),
        ("form", f"17. {item17}."),
        *_special_assessment_lines(f),
        *_other_due_lines(f),
        *_other_notice_lines(f),
        ("gap", ""),
        ("form", "Accompanying documents (68 Pa.C.S. § 5407(a)): " + _documents_line(f)),
        ("gap", ""),
        (
            "form_note",
            "Notice to the purchaser. Under 68 Pa.C.S. § 5407(c), “A purchaser is not liable "
            "for any unpaid assessment or fee greater than the amount set forth in the "
            "certificate prepared by the association.” Under § 5407(d), “The purchase "
            "contract is voidable by the purchaser until the certificate has been provided and "
            "for five days thereafter or until conveyance, whichever first occurs.”",
        ),
        (
            "form_note",
            f"This certificate states amounts as of {_long(f.as_of)}, the date shown on the "
            "attached account statement. It is not a payoff statement. The payoff page after it "
            "gives the amount to pay at closing. Assessments, fees and "
            "other charges that come due after that date remain payable by the owner of the Unit "
            "when they come due.",
        ),
    ]
    # One block per item (and the top, the additional information, the
    # documents, the notice), each after a little air ("itemgap").
    blocks: list[list] = [[]]
    for style, text in body:
        numbered = style == "form" and re.match(r"\d+\. ", text or "")
        if style == "gap" or numbered:
            if blocks[-1] and any(st != "itemgap" for st, _ in blocks[-1]):
                blocks.append([])
            if not blocks[-1]:
                blocks[-1].append(("itemgap", ""))
            if style == "gap":
                continue
        blocks[-1].append((style, text))
    return [b for b in blocks if any(st != "itemgap" for st, _ in b)] + [_signature_block(f)]


def _answered(value, what: str) -> str:
    """An item the board must answer (C-8): "[not yet answered]" when blank."""
    return _unanswered(what) if value is None else _rb(value)


def _other_due_lines(f) -> list:
    """C-8: charges currently due that are not common expense or special
    assessments (fees, fines, interest): disclosed beside item 2, so § 5407(c)
    covers them too."""
    if not f.other_due:
        return []
    listed = "; ".join(f"{title} {format_cents(cents)}" for title, cents in f.other_due)
    total = format_cents(sum(cents for _t, cents in f.other_due))
    return [
        ("gap", ""),
        (
            "form",
            "Additional information: other amounts currently due from the selling unit owner "
            f"(not common expense or special assessments): {_rb(listed)}; total {_rb(total)}, "
            "per the attached account statement (Attachment A).",
        ),
    ]


def _other_notice_lines(f) -> list:
    if not f.other_notices:
        return []
    return [
        ("gap", ""),
        (
            "form",
            "Additional information: other notices and reported matters on file for the Unit "
            f"(not alterations or improvements): {_rb(f.other_notices)}.",
        ),
    ]


def _capital_contribution_lines(f) -> list:
    from ledger.capital_contribution import date_words

    t = f.capital_contribution
    if t is None:
        later = f.capital_contribution_later
        return [("form", f"Capital contribution: {later}")] if later else []
    exempt = ", ".join(label.lower() for _k, label in t.exemptions)
    return [
        (
            "form",
            "Capital contribution: on the transfer of title the buyer pays the Association a "
            f"capital contribution of {_rb(format_cents(t.amount_cents))} ({t.basis}) to the "
            f"{_rb(t.fund_words)}" + (f" ({_rb(t.citation)})" if t.citation else "") + ". It is "
            f"not an advance payment of assessments.{date_words(t)}"
            + (f" Transfers the board may exempt: {exempt}." if exempt else ""),
        )
    ]


def _special_assessment_lines(f) -> list:
    if not f.special_assessments:
        return []
    parts = []
    for sa in f.special_assessments:
        rows = sa["installments"]
        billed = [r for r in rows if r["billed"]]
        later = [r for r in rows if not r["billed"]]
        share = format_cents(sa["share_cents"])
        text = f"{sa['title']}: the Unit's share {share} in {len(rows)} installment(s)"
        if billed:
            open_cents = sum(r["open_cents"] or 0 for r in billed)
            text += (
                f"; billed {len(billed)} ({format_cents(sum(r['cents'] for r in billed))}, of "
                f"which {format_cents(open_cents)} is still open)"
            )
        if later:
            text += (
                f"; not yet billed {len(later)} ({format_cents(sum(r['cents'] for r in later))}), "
                f"due {_short(later[0]['due_on'])}"
                + (f" to {_short(later[-1]['due_on'])}" if len(later) > 1 else "")
            )
        parts.append(text)
    return [
        ("gap", ""),
        (
            "form",
            "Additional information: special assessments (beyond item 2, which states only "
            "what is currently due): " + _rb("; ".join(parts)) + ".",
        ),
    ]


def _documents_line(f) -> str:
    if not f.documents:
        return _unanswered("no governing documents are listed") + "."
    parts = []
    for label, title, through, ref, cleared in f.documents:
        text = _rb(label) + (f" ({_rb(title)})" if label == "Amendment" else "")
        text += (
            f", as amended through {_rb(_long(through))}"
            if through
            else f", {_unanswered('amended through')}"
        )
        text += f", recorded at {_rb(ref)}" if ref else f", {_unanswered('recording reference')}"
        if not cleared:
            text += f", {_rb('[not yet cleared by the virus scan]')}"  # B-1, drafts only
        parts.append(text)
    return "; ".join(parts) + "; furnished with this certificate as Attachment E."


def _signature_block(f) -> list:
    requested = f" on {_rb(_long(f.requested_on))}" if f.requested_on else ""
    out = [
        ("itemgap", ""),
        ("itemgap", ""),
        ("form", f"Requested by: {_rb(f.requester)}{requested}"),
    ]
    s = f.signed
    if s is None:
        out += [
            (
                "form",
                _rb("Draft for review: not issued.")
                + " The person who issues it signs it electronically; their name, capacity and "
                "authority appear here.",
            )
        ]
        return out
    out += [
        (
            "form",
            f"Issued on behalf of {_rb(f.association)} by: {_rb(s['name'])}, {_rb(s['capacity'])}.",
        ),
        ("form", f"Authority: {_rb(s['authority'])}."),
        ("form", f"Signed electronically on {_rb(s['at'])}."),
    ]
    if s.get("seal_sha256"):
        out.append(
            (
                "form_note",
                "This file is sealed with the association's document seal (seal certificate "
                f"fingerprint {s['seal_sha256'][:16]}); any change after issue breaks the seal. "
                "Check a copy with Verify a signed document in the portal.",
            )
        )
    else:
        out += [
            (
                "form_note",
                "This file is not sealed (no document seal is set up). Where a signature in ink "
                "is wanted, print it and sign below.",
            ),
            ("gap", ""),
            ("gap", ""),
            ("form", "_______________________________________          ____________________"),
            ("form", f"For {pdf.plain(f.association)}" + " " * 30 + "Date"),
        ]
    return out


PAYOFF_TITLE = "PAYOFF STATEMENT"


def payoff_paragraphs(p, f, *, number: str, account: str, alone: bool = False) -> list:
    """The payoff page (D-PAYOFF; ``ledger.payoff.Payoff``): what to pay, through
    which day, and where. ``alone``: issued by itself, so it is signed here."""
    from ledger.books.statements import _row

    profile = CommunityProfile.get()
    contact = pdf.plain((profile.letter_contact or profile.signin_help_contact or "").strip())
    with_certificate = "" if alone else f", prepared with resale certificate {_rb(number)}"
    out = [
        *pdf.letterhead(),
        ("formhead", PAYOFF_TITLE),
        ("gap", ""),
        (
            "form",
            f"For {_rb(f.home)}{f', account {_rb(account)}' if account else ''}, as of "
            f"{_rb(_long(p.as_of))}{with_certificate}. This is the statement by "
            f"{_rb(f.association)} of the unpaid assessments and surplus credits under "
            "68 Pa.C.S. § 5315(h).",
        ),
        ("gap", ""),
        ("row", _row("Balance today", _signed_cents(p.balance_cents))),
    ]
    out += [
        ("row", _row(f"{title}, due {_short(due)}", format_cents(cents)))
        for title, due, cents in p.coming
    ]
    out += [
        ("row", _row(f"{title}, {_short(on)}, if unpaid", format_cents(cents)))
        for title, on, cents in p.added
    ]
    if p.fee_cents:
        out.append(("row", _row("Resale certificate fee", format_cents(p.fee_cents))))
    if p.contribution_cents:
        out.append(
            ("row", _row("Capital contribution from the buyer", format_cents(p.contribution_cents)))
        )
    out += [
        (
            "rowhead",
            _row("Total to pay at closing" if f.for_sale else "Total", format_cents(p.total_cents)),
        ),
        ("gap", ""),
        (
            "form",
            f"{_rb(f'Good through {_long(p.good_through)}.')} If closing is later, ask for an "
            "updated page.",
        ),
    ]
    if p.coming:
        out.append(
            ("form", "Leave out an assessment that comes due after the day the account is paid.")
        )
    if p.surplus_cents:
        out.append(
            (
                "form",
                "Surplus fund credits (68 Pa.C.S. § 5313) already taken off the balance: "
                f"{_rb(format_cents(p.surplus_cents))}.",
            )
        )
    if p.credit_left_cents:
        out.append(
            (
                "form",
                f"A credit of {_rb(format_cents(p.credit_left_cents))} is left on the owner's "
                "account. It belongs to the owner and is not taken off anything the buyer pays.",
            )
        )
    if p.processing_cents:
        out.append(
            (
                "form",
                f"Bank payments of {_rb(format_cents(p.processing_cents))} are on their way and "
                "are not taken off until they clear.",
            )
        )
    remit = ", ".join(x.strip() for x in (profile.remit_to or "").splitlines() if x.strip())
    ask = f"ask the Association at {contact}" if contact else "ask the Association"
    out += [
        ("gap", ""),
        (
            "form",
            f"{_rb('Where to pay.')} Make the check payable to {_rb(f.association)}"
            + (f" and send it to {_rb(remit)}." if remit else f"; {ask} where to send it.")
            + f" Write {_rb(f.home)} on it. For a bank transfer, {ask} for the details, and "
            "confirm them by phone before sending: the Association never emails a change to them.",
        ),
    ]
    if f.for_sale:
        out.append(
            (
                "form",
                f"{_rb('After closing.')} Send the buyer's name, mailing address and the deed date "
                f"to the Association{f' ({contact})' if contact else ''}, so the account moves to "
                "the new owner.",
            )
        )
    out.append(
        (
            "form_note",
            "This statement is binding on the Association, its Executive Board and every unit "
            "owner (68 Pa.C.S. § 5315(h)). A charge made after the date above for something not "
            "known then, such as a returned payment or a late fee on a special assessment "
            "installment, is not in it.",
        )
    )
    return out + _signature_block(f) if alone else out


def _signed_cents(cents: int) -> str:
    return f"-{format_cents(-cents)}" if cents < 0 else format_cents(cents)


def resale_attachment(paragraphs: list, letter: str, f) -> list:
    """An attachment: its letterhead, its title (replacing the second
    paragraph when that is a heading), then which certificate it belongs to."""
    key = letter
    if letter == "B" and not f.statements_label:
        key = "B-cash"
    title = f"Attachment {letter}: {RESALE_ATTACHMENTS[key]}"
    note = (
        "small",
        f"Attachment {letter} to the resale certificate for {f.home} as of {_long(f.as_of)}.",
    )
    head = paragraphs[:1]
    rest = paragraphs[1:]
    if letter == "A":
        # B-8: the statement keeps its own title below; the attachment's
        # heading is always there. Any other credit on the account is not
        # item 2's surplus credit (§ 5313), so it is named here.
        extra = []
        if f.other_credit_cents:
            credit = format_cents(f.other_credit_cents)
            extra = [("small", f"Account credit (not a surplus fund credit): {credit}.")]
        return [*head, ("heading", title), note, *extra, *rest]
    if rest and rest[0][0] == "heading":
        rest = rest[1:]
        return [*head, ("heading", title), note, *rest]
    return [*head, note, *rest]


def cash_position_paragraphs(pos) -> list:
    """Attachment B without regularly prepared statements: cash by fund."""
    from ledger.books.statements import _row

    return [
        ("small", f"Cash by fund, {pos.label[:1].lower()}{pos.label[1:]}."),
        ("rowhead", _row("Fund", "Cash")),
        ("row", _row("Operating fund", format_cents(pos.operating))),
        ("row", _row("Reserve fund", format_cents(pos.reserve))),
        ("rowhead", _row("Total", format_cents(pos.total))),
    ]


def insurance_summary_paragraphs(f) -> list:
    """Attachment D: each policy in force (Renewals)."""
    from ledger.books.statements import _row

    out: list = []
    if not f.insurance:
        return [("normal", "No policy in force is recorded under Renewals.")]
    for p in f.insurance:
        out += [("subheading", p["kind"]), ("row", _row("Carrier", p["carrier"]))]
        # D205: the declarations page's fields, each only when recorded.
        for label, key in (
            ("Insurance group", "insurer_group"),
            ("AM Best rating", "am_best_rating"),
            ("Policy number", "policy_number"),
            ("Named insured", "named_insured"),
            ("Agent or broker", "agency"),
            ("Agent's phone", "agency_phone"),
        ):
            if p.get(key):
                out.append(("row", _row(label, p[key])))
        out.append(("row", _row("Term", f"{_short(p['starts_on'])} to {_short(p['ends_on'])}")))
        lines = p.get("lines") or []
        if lines:
            for x in lines:
                value = x["limit"] or "-"
                extra = []
                if x.get("deductible_cents"):
                    extra.append(f"deductible {format_cents(x['deductible_cents'])}")
                if x.get("coinsurance_percent") is not None:
                    extra.append(f"coinsurance {x['coinsurance_percent']}%")
                if x.get("valuation"):
                    extra.append(x["valuation"].lower())
                if extra:
                    value += f" ({', '.join(extra)})"
                out.append(("row", _row(x["name"], value)))
                if x.get("location"):
                    out.append(("small", f"Location: {pdf.plain(x['location'])}"))
        else:
            out.append(("row", _row("Per occurrence", format_cents(p["coverage_cents"]))))
            if p.get("aggregate_cents"):
                out.append(("row", _row("Aggregate", format_cents(p["aggregate_cents"]))))
            if p.get("deductible_cents"):
                out.append(("row", _row("Deductible", format_cents(p["deductible_cents"]))))
        if p.get("terrorism"):
            out.append(("row", _row("Terrorism coverage", p["terrorism"])))
        for label, key in (
            ("Blanket additional insureds", "additional_insureds"),
            ("Waiver of subrogation", "waiver_of_subrogation"),
        ):
            if p.get(key) is not None:
                out.append(("row", _row(label, "Yes" if p[key] else "No")))
        if p.get("coverage_reduced"):
            note = p.get("coverage_reduced_note") or "see the policy"
            out.append(("normal", f"Coverage was reduced at renewal: {pdf.plain(note)}"))
    return out


def accompanying_paragraphs(f) -> list:
    """Attachment E's list page; each document's own pages follow it."""
    out: list = [
        (
            "normal",
            "Under 68 Pa.C.S. § 5407(a) these accompany the certificate. Their pages follow, in "
            "this order:",
        )
    ]
    for label, title, through, ref, cleared in f.documents:
        out.append(
            (
                "normal",
                f"{label}: **{pdf.plain(title)}**"
                + (f", as amended through {_long(through)}" if through else "")
                + (f", recorded at {pdf.plain(ref)}" if ref else "")
                + ("" if cleared else ", **[not yet cleared by the virus scan]**: not attached"),
            )
        )
    if not f.documents:
        out.append(("normal", "None is listed yet under Governing documents."))
    return out
