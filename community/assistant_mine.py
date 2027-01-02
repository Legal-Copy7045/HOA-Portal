"""The help assistant's "my home" answers (stage 2, owner 2026-12-17, D-ASSISTANT).

The AI only says what kind of question it is (an ``intent``); every figure,
date and title in the answer comes from the person's own records, read here
through the same scoped querysets as the pages, and never goes to the AI.

Homeowner view (owner 2026-12-17): only the person's current account, and
their own ARC requests and requests from their own time on it, however old;
never an earlier owner's, never anyone else's. Board view: what that board
member can already open (``for_user``), recusal and own matters kept.
"""

from __future__ import annotations

import dataclasses
import datetime
import re
from dataclasses import dataclass, field

from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from core import policy

# What the AI may say a question is about. Anything else is "none".
OWNER_INTENTS = (
    "balance",
    "statement",
    "my_arc",
    "my_requests",
    "next_meeting",
    "vendors",
    # D-ASSISTANT-CONTEXT (owner 2026-12-18: "What's my current payment method?" got the
    # balance card): each personal question gets its own answer.
    "payment_method",
    "statement_delivery",
    "my_home",
    # Owner 2026-12-18: "I just asked 'when is my next payment' and it couldn't answer".
    "next_payment",
    # D-ASSISTANT-LOOKUPS (owner 2026-12-29: "Both"): community.assistant_lookups.
    "my_violations",
    "my_payments",
    "events",
    "open_votes",
    "announcements",
    "decisions",
    "funds",
    "budget_status",
)
BOARD_INTENTS = (
    "arc_queue",
    "waiting",  # the homeowner view answers it too, from that side's to-dos
    # The board's own lists (D-ASSISTANT-LOOKUPS): community.assistant_board.
    "past_due",
    "unpaid_bills",
    "home",
    "violations",
    "owner_requests",
    "vendor_insurance",
    "inspections",
)
# About the person's own records, but nothing above: said plainly, never another card.
OTHER_MINE = "other_mine"
INTENTS = ("none", *OWNER_INTENTS, *BOARD_INTENTS, OTHER_MINE)

# A question about the person's own things: worth asking the AI what it is
# even when no passage matched (otherwise nothing is sent at all).
PERSONAL = re.compile(
    r"\b(my|mine|me|i|i'm|im|we|our|ours|owe|balance|status|waiting|queue|pending|next|"
    r"recommend\w*|vendors?|contractors?|reviews?|rated|rating|"
    # The live lookups' own words (D-ASSISTANT-LOOKUPS).
    r"violations?|payments?|paid|unpaid|overdue|late|behind|delinquent|bills?|invoices?|insurance|"
    r"inspections?|requests?|events?|happening|calendar|weekend|votes?|voting|elections?|"
    r"surveys?|announcements?|news|decide[ds]?|decisions?|resolutions?|minutes|budget|reserves?|"
    r"funds?|lot)\b",
    re.I,
)
MAX_LINES = 5

# A general question's follow-on (D-ASSISTANT-CONTEXT, owner 2026-12-18: "tell me about
# assessments" -> the documents, what the budget sets and "see what you currently owe?").
FOLLOW_LABELS = {
    "balance": "See what you currently owe",
    "statement": "See your latest statement",
    "my_arc": "Your open ARCs",  # owner 2026-12-19
    "my_requests": "See your questions to the board",
    "next_meeting": "See when the next meeting is",
    "vendors": "See which vendors neighbors rate",
    "arc_queue": "See the requests waiting for review",
    "waiting": "See what's waiting for you",
    "payment_method": "See how you pay",
    "statement_delivery": "See how your statements reach you",
    "my_home": "See your home's details",
    "next_payment": "See when your next payment is due",
    "my_violations": "See your violation notices",
    "my_payments": "See your latest payments",
    "events": "See what's coming up",
    "open_votes": "See the open votes",
    "decisions": "See what the board decided",
    "funds": "See the association's money",
    "budget_status": "See this year's budget so far",
}
# Clear questions about the person's own records, answered straight from the portal with no
# AI call (D-ASSISTANT-QUICK, owner 2026-12-18: "is there an improvement we can make to make
# him quicker?"). Each pattern must match the WHOLE question, so "can my balance be paid in
# installments?" still goes to the documents.
_OPT = r"(?:current |latest |last |newest |account |saved )?"
QUICK = (
    (
        "balance",
        r"(?:what(?:'s| is) my " + _OPT + r"balance|my " + _OPT + r"balance"
        r"|how much (?:do|does) (?:i|we) (?:currently )?owe(?: the (?:hoa|association))?"
        r"|what (?:do|does) (?:i|we) (?:currently )?owe(?: the (?:hoa|association))?"
        r"|do (?:i|we) owe (?:anything|money)(?: to the (?:hoa|association))?"
        # D-ASSISTANT-COMMON (owner 2026-12-18): the everyday ways owners ask it.
        r"|(?:account )?balance|am i (?:all )?paid up|are we (?:all )?paid up"
        r"|(?:am i|are we) (?:behind|current|up to date)(?: on (?:my|our) "
        r"(?:dues|assessments?|payments?|account))?"
        r"|is (?:my|our) account (?:current|up to date|paid(?: up)?|in good standing))",
    ),
    (
        "payment_method",
        r"(?:what(?:'s| is) my " + _OPT + r"(?:payment method|card on file|autopay)"
        r"|my " + _OPT + r"payment method|how am i paying|am i (?:on|set up for|signed up for) "
        r"autopay|is my autopay (?:on|set up)"
        r"|(?:which|what) (?:card|bank(?: account)?) (?:is|do i have) on file"
        r"|(?:which|what) (?:card|bank(?: account)?) (?:do|am) i pay(?:ing)? (?:with|from))",
    ),
    (
        "statement",
        r"(?:(?:show|send|give|get) me my " + _OPT + r"statement"
        r"|(?:download|see|get|view|open) my " + _OPT + r"statement"
        r"|(?:where(?:'s| is)|what(?:'s| is)) my " + _OPT + r"statement|my " + _OPT + r"statement)",
    ),
    (
        "statement_delivery",
        r"(?:(?:do|how do) i get my statements(?: by (?:email|mail|post))?"
        r"|are my statements (?:emailed|mailed|sent by (?:email|mail|post))"
        r"|how (?:are|do) my statements (?:get )?(?:sent|reach me|arrive))",
    ),
    (
        "my_home",
        r"(?:what(?:'s| is) my (?:lot(?: number)?|address|property address)"
        r"|which lot (?:am i|is mine|do i own)|my lot(?: number)?"
        r"|what lot (?:am i(?: on| in)?|is mine|do i own)"
        r"|what(?:'s| is) (?:my|the) (?:property |mailing )?address (?:you have )?on file)",
    ),
    (
        "my_arc",
        r"(?:(?:what(?:'s| is) the status of|where(?:'s| is)|how(?:'s| is)) my "
        r"(?:arc|architectural)(?: review)? (?:request|application)"
        r"|my (?:arc|architectural)(?: review)? (?:request|application)s?"
        r"|(?:has|have) my (?:\w+ ){0,2}(?:request|application|project|plans?|fence|shed|deck|"
        r"patio|pool|addition|garage|roof|siding|paint|porch) (?:been )?(?:approved|reviewed|"
        r"decided)"
        r"|did (?:the (?:committee|arc|board)|they) (?:approve|review|decide on) my "
        r"(?:\w+ ){0,2}(?:request|application|project|plans?|fence|shed|deck|patio|pool|"
        r"addition|garage|roof|siding|paint|porch))",
    ),
    (
        "next_meeting",
        r"(?:when(?:'s| is) the next (?:board |hoa |annual |community )?meeting"
        r"|next (?:board )?meeting)",
    ),
    # D-ASSISTANT-COMMON (owner 2026-12-18): who is on the board, from the Board and committees
    # page's own list. Quick only: the AI never names it, and the names never go to the AI.
    (
        "board",
        r"(?:who(?:'s| is| are) (?:on )?(?:the|our) (?:hoa |current )?board"
        r"(?: members| of directors)?"
        r"|who are the (?:hoa |current )?(?:board members|directors|officers)"
        r"|who(?:'s| is) (?:the |our )?(?:hoa |board )?(?:president|vice president|treasurer|"
        r"secretary)|who runs the (?:hoa|association))",
    ),
)
QUICK += (
    (
        "next_payment",
        r"(?:when(?:'s| is| are) my next (?:payment|bill|assessment|dues)(?: due)?"
        r"|when(?:'s| is| are) my (?:payment|bill|assessment|dues) due"
        r"|what(?:'s| is) my next (?:payment|bill)|when do i (?:next )?(?:pay|have to pay)"
        r"|when(?:'s| is) the next payment(?: due)?|when does (?:my )?autopay (?:next )?"
        r"(?:pay|take (?:it|the money|money)|charge me|run))",
    ),
)
# D-ASSISTANT-LOOKUPS (owner 2026-12-29). The lot number or address of a board question is read
# by the portal here: it is taken out before any question goes to the AI.
_DAYS = (
    r"(?: (?:today|tonight|tomorrow|this week|next week|this weekend|next weekend|"
    r"this month|next month|coming up|soon))?"
)
_PAST = (
    r"(?: (?:last month|this month|last year|this year|recently|lately|"
    r"at (?:the|its) last meeting))?"
)
_MY_HOME = r"(?: (?:on|for|against) (?:my|our) (?:home|house|lot|property|account))?"
_LATE = r"(?:past due|behind|late|overdue|delinquent)"
_ONE_HOME = (
    r"(?:lot (?:number |no\.? ?|# ?)?\d{1,5}|\d{1,5} [a-z][a-z' ]{2,40}?)"  # "165 orchard way"
)
QUICK += (
    (
        "my_violations",
        r"(?:do (?:i|we) have (?:any |an? )?(?:open |outstanding |current )?violations?"
        r"(?: notices?)?" + _MY_HOME + r"|(?:what are |show me |see )?(?:my|our) "
        r"(?:open |outstanding |current )?violations?(?: notices?)?"
        r"|(?:is|are) there (?:a |any )(?:open )?violations? (?:on|for|against) (?:my|our) "
        r"(?:home|house|lot|property|account))",
    ),
    (
        "my_payments",
        r"(?:did my (?:last |latest |most recent |autopay )?payment (?:go through|post|arrive|"
        r"clear|come through|get there)"
        r"|(?:did you (?:get|receive)|have you (?:got|gotten|received)) my "
        r"(?:last |latest )?payment"
        r"|(?:was|has) my (?:last |latest )?payment (?:been )?(?:received|posted|processed)"
        r"|(?:what(?:'s| is| was) |when was |show me )?my (?:last|latest|most recent) payments?"
        r"|(?:show me |see )?my (?:recent payments|payments|payment history))",
    ),
    (
        "waiting",
        r"(?:what do i (?:still )?(?:need|have) to do|what needs doing"
        r"|what(?:'s| is) waiting (?:for|on) me|(?:is )?(?:there )?anything waiting (?:for|on) me"
        r"|(?:do i have |is there )?anything (?:i need |for me )?to do"
        r"|what(?:'s| is) on my (?:to-?do )?list|my (?:to-?dos?|to-?do list|items))",
    ),
    (
        "events",
        r"(?:(?:what(?:'s| is)|is anything|anything|is there anything) (?:happening|going on)"
        r"(?: in the (?:community|neighborhood))?"
        + _DAYS
        + r"|what(?:'s| is) on the calendar"
        + _DAYS
        + r"|what(?:'s| is) coming up|(?:any |what |are there any |what are the |the )?"
        r"(?:upcoming |next )?(?:community )?events(?: are(?: there)?)?" + _DAYS + r")",
    ),
    (
        "open_votes",
        r"(?:when does (?:the )?(?:voting|vote|election|survey) (?:close|end)"
        r"|(?:is there|are there) (?:an? |any )(?:open )?(?:votes?|elections?|surveys?)"
        r"(?: open| going on)?(?: right now| now)?"
        r"|is voting open(?: now| right now)?|what can i vote on(?: now| right now)?"
        r"|(?:any )?open (?:votes|elections|surveys))",
    ),
    (
        "announcements",
        r"(?:(?:what are |show me |see )?(?:the )?(?:latest|recent|new|newest|last) "
        r"(?:announcements?|news)|(?:is there )?any (?:new )?(?:news|announcements)"
        r"|announcements)",
    ),
    (
        "decisions",
        r"(?:what (?:did|has) the board (?:decided?|approved?|voted? on|passed|pass)"
        + _PAST
        + r"|what was decided"
        + _PAST
        + r"|(?:the )?(?:latest|recent|newest|last) (?:board )?"
        r"(?:decisions?|resolutions?))",
    ),
    (
        "funds",
        r"(?:how much (?:money )?(?:is|do we have|does the (?:hoa|association) have) in "
        r"(?:the |our )?(?:reserves?|reserve fund|reserve account|bank|operating (?:fund|account))"
        r"|what(?:'s| is) (?:in )?(?:the |our )?(?:reserves?(?: fund)?(?: balance)?)"
        r"|how much money does the (?:hoa|association) have)",
    ),
    (
        "budget_status",
        r"(?:(?:are we|is the (?:hoa|association)) (?:over|under|on|within) (?:the )?budget"
        r"(?: this year| so far)*|how(?:'s| is) (?:the|our) budget(?: doing| looking)?"
        r"(?: this year| so far)*|how are we doing (?:against|on) (?:the|our) budget)",
    ),
    (
        "past_due",
        r"(?:(?:which|what|how many) (?:homes?|houses?|lots?|owners?|accounts?) (?:are|is) "
        + _LATE
        + r"(?: right now| now| on (?:their )?(?:dues|assessments|payments))?"
        r"|who(?:'s| is) " + _LATE + r"(?: on (?:their )?(?:dues|assessments|payments))?"
        r"|who (?:owes(?: us| the (?:hoa|association))?(?: money)?|hasn't paid"
        r"(?: (?:their )?(?:dues|assessments?))?)"
        r"|(?:show me )?(?:the )?(?:past due|delinquent|overdue) (?:homes|accounts|owners))",
    ),
    (
        "unpaid_bills",
        r"(?:(?:what|which) (?:vendor )?(?:bills|invoices) (?:are|do we have) (?:still )?"
        r"(?:unpaid|open|due|outstanding|to pay|to be paid)"
        r"|(?:show me )?(?:the |our )?(?:unpaid|open|outstanding) (?:vendor )?(?:bills|invoices)"
        r"|what do we owe (?:our |the )?vendors)",
    ),
    (
        "violations",
        r"(?:(?:what|which|how many) violations are (?:open|there)|(?:are there )?(?:any )?"
        r"(?:show me )?(?:the |all )?open violations|which homes have (?:open )?violations)",
    ),
    (
        "owner_requests",
        r"(?:(?:what|which|how many) (?:owner )?requests are (?:open|waiting|unanswered)"
        r"|(?:show me )?(?:the |all )?open (?:owner )?requests"
        r"|(?:which|what) (?:owner )?requests (?:need|still need) an answer)",
    ),
    (
        "vendor_insurance",
        r"(?:(?:whose|which vendors?(?:'s|')?) insurance (?:is |has |has been |is about to )?"
        r"(?:expir(?:ing|ed|es?)|ended|lapsed|run out|out of date)(?: soon)?"
        r"|(?:show me )?(?:the )?vendors?'? insurance)",
    ),
    (
        "inspections",
        r"(?:when(?:'s| is) the next inspection(?: due)?"
        r"|(?:what|which) inspections are (?:due|coming up|next)|(?:the )?upcoming inspections)",
    ),
    (
        "home",
        r"(?:(?:show me |tell me about |look up |open )?lot (?:number |no\.? ?|# ?)?\d{1,5}"
        r"|what(?:'s| is) (?:open|going on) (?:on|for|at|with) "
        + _ONE_HOME
        + r"|(?:what|how much|does|do) (?:does |do )?"
        + _ONE_HOME
        + r" (?:have open|owe(?: us)?"
        r"|owe anything|have any(?: open)? (?:violations|requests))"
        r"|is " + _ONE_HOME + r" (?:" + _LATE + r"|paid up|current)"
        r"|who (?:owns|lives (?:at|in|on)) " + _ONE_HOME + r")",
    ),
)
_QUICK = tuple((intent, re.compile(pattern)) for intent, pattern in QUICK)


def quick_for(user, question: str) -> str | None:
    """``quick_intent``, but an address must be one of the community's: "What's going on at 7
    tonight?" asks about no home."""
    from community import assistant_board

    kind = quick_intent(question)
    if kind != "home" or assistant_board.says_lot(question):
        return kind
    return kind if assistant_board.homes_named(user, question) else None


def quick_intent(question: str) -> str | None:
    """The intent of a short, clear question about the person's own records, or None."""
    q = (question or "").lower().replace("\u2019", "'")
    q = " ".join(q.split()).strip(" ?!.")
    q = re.sub(r"^(?:(?:please|hi|hey|hello|acorn)[, ]+)+", "", q)
    q = re.sub(r"[, ]+please$", "", q).strip(" ,?!.")
    for intent, pattern in _QUICK:
        if pattern.fullmatch(q):
            return intent
    return None


ASSESSMENTS = re.compile(r"\b(assessments?|dues|hoa fees?|monthly fees?)\b", re.I)
# The person's own open requests: the ARC list's Open tab without drafts (stand-in SIR-502: a
# request approved pending its township permit is still open and waiting on the owner).
OWN_OPEN_ARC = (
    "neighbors",
    "submitted",
    "in_review",
    "changes_requested",
    "approved_pending_permit",
    "permit_review",
    "appeal",
)
OPEN_ARC = ("neighbors", "submitted", "in_review", "permit_review", "changes_requested", "appeal")


@dataclass
class Line:
    text: str
    url: str = ""
    # In an answer by text (D-SMS-HELPER): other words, "" to leave the line out, None as it is.
    by_text: str | None = None
    # Only says that there is more on the page: a text gives the page's link instead.
    more: bool = False


@dataclass
class Mine:
    intent: str
    heading: str
    lines: list[Line] = field(default_factory=list)
    link: tuple[str, str] | None = None  # (label, url)
    # The board's own figures, about other homes: never copied into a request the member sends
    # from the conversation, which others of their home may read (D-ASSISTANT-LOOKUPS).
    board: bool = False


# Questions only a home's account can answer (owner 2026-12-21: "When is my next payment" from a
# login with no home was listed as a question the guide couldn't answer).
ACCOUNT_ONLY = (
    "balance",
    "statement",
    "payment_method",
    "statement_delivery",
    "my_home",
    "next_payment",
    "my_payments",
)
# Questions the portal's own records answer (or don't), never a gap the Community guide fills.
FROM_RECORDS = frozenset(
    {*ACCOUNT_ONLY, *OWNER_INTENTS[OWNER_INTENTS.index("my_violations") :], *BOARD_INTENTS}
)
NO_HOME = (
    "This login isn't on any home's account, so there's no balance, statement or payment for "
    "me to show. If you own a home here, sign in with the login linked to it, or ask the board "
    "to add you to the account."
)


def no_home(user, intent: str) -> Mine | None:
    """The plain answer to an account question from a login that may not read a home's account
    (a board, staff or sysadmin login with no home, a tenant), never the AI and never a gap the
    Community guide could fill. None for other questions, or when the login has an account."""
    if intent not in ACCOUNT_ONLY or policy.can(user, "ledger.view_own"):
        return None
    return Mine(intent, "Your account", [Line(NO_HOME)])


# What a board answer needs: its page's permission and the page (its feature switch).
BOARD_NEEDS = {
    "arc_queue": ("arc.view_all", "arc_list"),
    "past_due": ("finance.view", "collections"),
    "unpaid_bills": ("finance.view", "payables_aging"),
    "home": ("lot.view_all", "lot_list"),
    "violations": ("violation.view_all", "violations"),
    "owner_requests": ("request.manage", "requests"),
    "vendor_insurance": ("finance.view", "vendors"),
    "inspections": ("inspection.view", "inspections"),
}
# Every page whose switch decides what an answer shows: a carried conversation goes when one is
# turned off (assistant_views._access).
PAGES = tuple(
    sorted(
        {page for _permission, page in BOARD_NEEDS.values()}
        | {"announcements", "budgets", "calendar", "lot_ledger", "meetings", "owner_budget"}
        | {"reserve_plan", "resolutions", "voting"}
    )
)


def board_first(user, intent: str, request) -> Mine | None:
    """A board question asked in Homeowner Mode by someone whose Board Mode answers it: where
    to ask it."""
    from core import features, navigation

    permission, page = BOARD_NEEDS.get(intent, ("", ""))
    if not permission or not policy.can(user, permission):
        return None
    if not features.url_name_enabled(page, request):
        return None
    groups = policy.roles_for(user).groups
    if request is None or intent not in BOARD_INTENTS or not navigation.has_toggle(groups):
        return None
    if board_side(user, request):
        return None
    mode = f"{navigation.mode_name(groups)} Mode"
    words = f"I answer that in {mode}. Switch to it at the top of the page or menu and ask again."
    return Mine(intent, f"A question for {mode}", [Line(words)])


def instead(user, intent: str, request) -> Mine | None:
    """What to say when ``answer`` has nothing for this person here, or None."""
    return no_home(user, intent) or board_first(user, intent, request)


def personal(question: str) -> bool:
    return bool(PERSONAL.search(question or ""))


def board_side(user, request) -> bool:
    """The board view of a board or staff member (D116): presentation only, so
    the permission checks below still decide what is read."""
    from core import navigation

    groups = policy.roles_for(user).groups
    if not navigation.has_toggle(groups):
        # No switch: the board and staff pages they can open are theirs.
        return any(policy.can(user, f"guide.{s}") for s in ("manager", "arc", "auditor"))
    if request is None:
        return False
    return navigation.current_mode(request, groups) == navigation.BOARD_MODE


def _url(name: str, *args, request=None) -> str:
    from core import features

    if not features.url_name_enabled(name, request):
        return ""
    try:
        return reverse(name, args=args)
    except NoReverseMatch:
        return ""


def _link(label: str, name: str, request=None):
    url = _url(name, request=request)
    return (label, url) if url else None


def _current_roles(user):
    """The person's roles without former ownership periods: the homeowner
    answers cover today's account only."""
    return dataclasses.replace(policy.roles_for(user), former_periods=())


def _money(cents: int) -> str:
    from core.money import format_cents

    return format_cents(cents)


def _time(at: datetime.datetime) -> str:
    return f"{at:%I:%M %p}".lstrip("0")


def _day(d: datetime.date | datetime.datetime) -> str:
    if isinstance(d, datetime.datetime):
        d = timezone.localtime(d).date()
    return f"{d:%B} {d.day}, {d.year}"


def _arc_line(r, request, homes: int = 1) -> Line:
    from arc import shown

    words = f"{r.title}: {shown.label(r)} (sent {_day(r.created_at)})"
    return Line(
        words,
        _url("arc_detail", r.pk, request=request),
        by_text=f"{r.lot.street_address}: {words}" if homes > 1 else None,
    )


# --- Homeowner answers ------------------------------------------------------------------


def _balance(user, request) -> Mine | None:
    from community.models import Lot
    from ledger import accounts, services
    from payments import opening_hold

    if not policy.can(user, "ledger.view_own"):
        return None
    roles = _current_roles(user)
    lots = list(Lot.objects.for_user(user).filter(pk__in=roles.account_lot_ids).order_by("number"))
    out = Mine("balance", "Your account")
    for lot in lots:
        since = accounts.household_since(lot.pk)
        if since is None:
            continue
        balance = services.owner_statement(lot.pk, since).balance
        due = services.amount_due(lot.pk)
        where = f"{lot.street_address}: " if len(lots) > 1 else ""
        if balance > 0:
            words = f"{where}you owe {_money(balance)}"
            if due.due_on and due.amount_cents:
                words += f", {'overdue since' if due.past_due else 'due by'} {_day(due.due_on)}"
        elif balance < 0:
            words = f"{where}you're {_money(-balance)} in credit"
        else:
            words = f"{where}nothing is owed" + (
                " through the portal; older balances aren't loaded yet"
                if opening_hold.balance_unknown(lot.pk)
                else ""
            )
        out.lines.append(Line(words + "."))
        coming = list(services.upcoming_within(balance, lot_id=lot.pk, days=60))
        if coming:
            c = coming[0]
            out.lines.append(
                Line(
                    f"{where}next charge: {c.description}, "
                    f"{_money(c.amount_cents)} on {_day(c.due_on)}."
                )
            )
    if not out.lines:
        out.lines.append(Line("I don't see an account in your name today."))
    out.link = _link("Open My account", "my_account", request)
    return out


def _next_payment(user, request) -> Mine | None:
    """When the next payment is due and how much (owner 2026-12-18: "when is my next payment"
    couldn't be answered): what is owed now and by when, the next charge that credit doesn't
    cover (looking a year ahead, Aikido PR 238), and when autopay takes the next payment if it
    is on. From the person's own account only."""
    from ledger import accounts, services
    from payments import opening_hold
    from payments import services as payments

    if not policy.can(user, "ledger.view_own"):
        return None
    lots = _account_lots(user)
    out = Mine("next_payment", "Your next payment")
    for lot in lots:
        since = accounts.household_since(lot.pk)
        if since is None:
            continue
        where = f"{lot.street_address}: " if len(lots) > 1 else ""
        balance = services.owner_statement(lot.pk, since).balance
        owed = balance > 0
        if owed:
            due = services.amount_due(lot.pk)
            words = f"You owe {_money(balance)} now"
            if due.due_on and due.amount_cents:
                words += f", {'overdue since' if due.past_due else 'due by'} {_day(due.due_on)}"
            out.lines.append(Line(f"{where}{words}."))
        elif balance < 0:
            out.lines.append(Line(f"{where}You're {_money(-balance)} in credit."))
        coming = list(services.upcoming_within(balance, lot_id=lot.pk, days=400))
        payable = next((c for c in coming if not c.covered_by_credit), None)
        if payable is not None:
            out.lines.append(
                Line(
                    f"{where}Next charge: {payable.description}, "
                    f"{_money(payable.amount_cents)} due {_day(payable.due_on)}."
                )
            )
            owed = True
        elif coming:
            out.lines.append(
                Line(
                    f"{where}Your credit covers the charges due through {_day(coming[-1].due_on)}."
                )
            )
        elif not owed:
            owes = (
                "Nothing is owed through the portal (older balances aren't loaded yet)"
                if opening_hold.balance_unknown(lot.pk)
                else "Nothing is owed"
            )
            out.lines.append(Line(f"{where}{owes} and no charges are scheduled yet."))
        info = payments.payment_method_summary(user, lot)
        if not info:
            continue
        if info["autopay"] == "on" and info.get("next_on"):
            amount = info.get("next_cents") or 0
            how = f", from the {info['autopay_method']}" if info["autopay_method"] else ""
            words = (
                f"Autopay takes {_money(amount)} on {_day(info['next_on'])}"
                if amount
                else f"Autopay's next date is {_day(info['next_on'])}, and your credit covers it"
            )
            # How they pay stays out of a text.
            full = f"{where}{words}{how if amount else ''}."
            out.lines.append(Line(full, by_text=f"{where}{words}."))
        elif info["autopay"] == "paused":
            out.lines.append(Line(f"{where}Autopay is paused: the last payment didn't go through."))
        elif info["autopay"] == "off":
            tail = ", so you pay it yourself" if owed else ""
            out.lines.append(Line(f"{where}Autopay is off{tail}."))
    if not out.lines:
        out.lines.append(Line("I don't see an account in your name today."))
    out.link = _link("Open My account", "my_account", request)
    return out


def _statement(user, request) -> Mine | None:
    """A download button per account home: the same PDF as My account's
    (owner 2026-12-17: the person taps it; the assistant sends nothing)."""
    from community.models import Lot

    if not policy.can(user, "ledger.view_own"):
        return None
    roles = _current_roles(user)
    lots = list(Lot.objects.for_user(user).filter(pk__in=roles.account_lot_ids).order_by("number"))
    out = Mine("statement", "Your statement")
    for lot in lots:
        url = _url("my_statement_pdf", lot.pk, request=request)
        if url:
            words = "Download your statement (PDF)"
            out.lines.append(
                Line(f"{words}: {lot.street_address}" if len(lots) > 1 else words, url)
            )
    if not out.lines:
        out.lines.append(Line("I don't see an account in your name today."))
    out.link = _link("Open My account", "my_account", request)
    return out


def _my_arc(user, request, open_only: bool = False) -> Mine | None:
    from arc.models import ArcRequest
    from core.scoping import owner_era_q

    if not policy.can(user, "arc.submit"):
        return None
    roles = _current_roles(user)
    rows = list(
        ArcRequest.objects.for_user(user)
        .filter(lot_id__in=roles.account_lot_ids)
        .filter(owner_era_q(roles))
        .exclude(state="draft")
        .filter(**({"state__in": OWN_OPEN_ARC} if open_only else {}))
        .order_by("-created_at")[: MAX_LINES + 1]
    )
    if open_only:
        # The follow-on under a general ARC question (owner 2026-12-19: "your open ARCs").
        out = Mine("my_arc", "Your open ARCs")
        for r in rows[:MAX_LINES]:
            out.lines.append(_arc_line(r, request, len(roles.account_lot_ids)))
        if not rows:
            out.lines.append(Line("You have no open ARCs just now."))
        elif len(rows) > MAX_LINES:
            out.lines.append(Line("More are on the Architectural requests page.", more=True))
        link = _url("arc_list", request=request)
        out.link = ("See all your ARCs", link + "?mine=1") if link else None
        return out
    out = Mine("my_arc", "Your architectural requests")
    for r in rows[:MAX_LINES]:
        out.lines.append(_arc_line(r, request, len(roles.account_lot_ids)))
    if not rows:
        out.lines.append(
            Line("I don't see any architectural requests from your time at your home.")
        )
    elif len(rows) > MAX_LINES:
        out.lines.append(Line("Older ones are on the Architectural requests page.", more=True))
    out.link = _link("Open Architectural requests", "arc_list", request)
    return out


ASKS_CLOSED = re.compile(r"\b(?:closed|answered|past|old|older|earlier|previous|all)\b", re.I)


def _my_requests(user, request, question: str = "") -> Mine | None:
    from operations.models import OPEN_REQUEST_STATES, OwnerRequest

    if not policy.can(user, "request.submit"):
        return None
    roles = _current_roles(user)
    asked = {w.lower() for w in ASKS_CLOSED.findall(question)}
    if re.search(r"\bopen\b", question, re.I):
        asked.discard("all")  # "all my open requests"
    every = bool(asked)
    rows = list(
        OwnerRequest.objects.for_user(user)
        .filter(
            lot_id__in=roles.account_lot_ids,
            requested_by_id=roles.filer_user_id,
            **({} if every else {"state__in": OPEN_REQUEST_STATES}),
        )
        .order_by("-created_at")[: MAX_LINES + 1]
    )
    out = Mine("my_requests", "Your requests" if every else "Your open requests")
    for r in rows[:MAX_LINES]:
        words = f"{r.subject}: {r.get_state_display()} (sent {_day(r.created_at)})"
        out.lines.append(
            Line(
                words,
                _url("request_detail", r.pk, request=request),
                by_text=f"{r.lot.street_address}: {words}"
                if r.lot_id and len(roles.account_lot_ids) > 1
                else None,
            )
        )
    if not rows:
        none = (
            "You haven't sent any requests."
            if every
            else "You don't have any open requests right now."
        )
        out.lines.append(Line(none))
    elif len(rows) > MAX_LINES:
        out.lines.append(Line("More are on the Requests page.", more=True))
    out.link = _link("Open Requests", "requests", request)
    return out


def _next_meeting(user, request, *, board: bool, question: str = "") -> Mine | None:
    from governance.models import Meeting, MeetingKind, MeetingStatus

    if not policy.can(user, "meeting.view"):
        return None
    qs = Meeting.objects.for_user(user).filter(
        status=MeetingStatus.SCHEDULED, starts_at__gte=timezone.now()
    )
    if not board:
        qs = qs.exclude(kind=MeetingKind.EXECUTIVE)
    out = Mine("next_meeting", "Next meeting")
    # "The next annual meeting", never "the annual budget at the next meeting".
    asked = re.search(
        r"\b(annual|board|special|committee|executive)(?:['\u2019]?s)? "
        r"(?:(?:home|homeowners?|owners?|members?|general|next|hoa)(?:['\u2019]s?)? ){0,2}"
        r"(?:meeting|session)",
        question.lower(),
    )
    kind = MeetingKind(asked.group(1)) if asked else None
    if kind == MeetingKind.EXECUTIVE and not board:
        kind = None  # owners aren't told of those, or that there is none
    m = (qs.filter(kind=kind) if kind else qs).order_by("starts_at").first()
    if m is None and kind:
        out.lines.append(Line(f"No {kind.value} meeting is on the calendar yet."))
    elif m is None:
        out.lines.append(Line("There's no meeting on the calendar yet."))
    else:
        at = timezone.localtime(m.starts_at)
        out.lines.append(
            Line(
                f"{m.title}: {_day(at)} at {_time(at)}",
                _url("meeting_detail", m.pk, request=request),
            )
        )
    out.link = _link("Open Meetings", "meetings", request)
    return out


def _account_lots(user):
    from community.models import Lot

    roles = _current_roles(user)
    return list(Lot.objects.for_user(user).filter(pk__in=roles.account_lot_ids).order_by("number"))


def _payment_method(user, request) -> Mine | None:
    """How the person pays: automatic payments and the saved bank, as the kind of method
    and its last four digits (never a bank's or the payment supplier's name)."""
    from payments import services as payments

    if not policy.can(user, "ledger.view_own"):
        return None
    lots = _account_lots(user)
    out = Mine("payment_method", "How you pay")
    for lot in lots:
        where = f"{lot.street_address}: " if len(lots) > 1 else ""
        info = payments.payment_method_summary(user, lot)
        if info is None:
            continue
        if info["autopay"] == "on":
            # The home's method, which another payer may have set up (release review BUG-001).
            how = f" from the {info['autopay_method']} on file" if info["autopay_method"] else ""
            out.lines.append(Line(f"{where}Autopay is on, paying {info['schedule']}{how}."))
        elif info["autopay"] == "paused":
            out.lines.append(Line(f"{where}Autopay is paused: the last payment didn't go through."))
        elif info["autopay"]:
            out.lines.append(Line(f"{where}Autopay is off."))
        if info["saved"]:
            whose = info.get("saved_whose") or "mine"
            if whose == "mine":
                words = f"Saved for one-time payments: your {info['saved']}."
            elif whose == "mine_unusable":
                words = f"Your saved {info['saved']} can't be used for this home just now."
            else:
                words = (
                    f"A {info['saved']} is saved by another payer of this home; "
                    "only they can pay from it."
                )
            out.lines.append(Line(f"{where}{words}"))
        elif info["autopay"] != "on":
            out.lines.append(Line(f"{where}No payment method is saved."))
    if not out.lines:
        out.lines.append(
            Line("Online payments aren't set up for your account, so nothing is saved.")
        )
    out.link = _link("Change how you pay", "my_account", request)
    return out


def _statement_delivery(user, request) -> Mine | None:
    """Whether statements and notices reach the person by email or by mail: their one
    delivery choice on My profile (community.services.statement_by_email)."""
    from community import services
    from community.models import ContactProfile, Person

    if not policy.can(user, "ledger.view_own"):
        return None
    person = Person.objects.for_user(user).filter(user=user).first()
    if person is None:
        return None
    profile = ContactProfile.objects.for_user(user).filter(person=person).first()
    out = Mine("statement_delivery", "How your statements reach you")
    if services.statement_by_email(person, profile):
        out.lines.append(Line("By email: statements and notices come to your inbox."))
    else:
        out.lines.append(Line("By mail: statements and notices come on paper."))
    out.link = _link("Change it on My profile", "my_profile", request)
    return out


def _my_home(user, request) -> Mine | None:
    """The person's own homes: lot number and address."""
    if not policy.can(user, "ledger.view_own"):
        return None
    out = Mine("my_home", "Your home")
    for lot in _account_lots(user):
        out.lines.append(Line(f"Lot {lot.number}, {lot.street_address}."))
    if not out.lines:
        out.lines.append(Line("I don't see a home in your name today."))
    elif (mail := _mail_line(user)) is not None:
        mail.by_text = ""  # a text stays short, and the board reads the replies
        out.lines.append(mail)
    out.link = _link("Open My home", "my_lot", request)
    return out


def _mail_line(user) -> Line | None:
    """Where letters on paper go: the home, or the address the person gave for mail."""
    from community.models import Person
    from community.services import postal_address

    person = Person.objects.for_user(user).filter(user=user).first()
    if person is None:
        return None
    address, source = postal_address(person)
    if source not in ("structured", "old"):
        return Line("Letters on paper go to your home's address.")
    words = ", ".join(line.strip() for line in address.splitlines() if line.strip())
    return Line(f"Letters on paper go to {words}.")


# --- Vendor reviews (release B) ---------------------------------------------------------

VENDOR_NOTE = (
    "Ratings from residents' published reviews, not a recommendation from the association."
)


def _trades_named(question: str, trades) -> list:
    """Trades whose name shares a word stem with the question ("plumber" ->
    Plumbing): matched by the portal, so vendor names never go to the AI."""
    words = {w[:5] for w in re.findall(r"[a-z]+", (question or "").lower()) if len(w) >= 4}
    found = []
    for t in trades:
        stems = {w[:5] for w in re.findall(r"[a-z]+", t.name.lower()) if len(w) >= 4}
        if stems & words:
            found.append(t)
    return found


def _vendors(user, request, question: str) -> Mine | None:
    from django.db.models import Max, Q

    from community import vendor_reviews
    from community.models_vendor_reviews import VendorReview

    if not policy.can(user, "vendor_review.view") or not vendor_reviews.feature_on():
        return None
    trades = _trades_named(question, vendor_reviews.active_trades())
    out = Mine("vendors", "What residents' reviews say")
    qs = vendor_reviews.directory(user)
    if trades:
        qs = qs.filter(trade__in=trades)
    qs = qs.annotate(
        latest=Max("reviews__created_at", filter=Q(reviews__state=VendorReview.State.APPROVED))
    )
    found = list(qs[: MAX_LINES + 1])
    for v in found[:MAX_LINES]:
        n = v.review_count or 0
        words = f"{v.name} ({v.trade.name}): {v.average_rating or 0:.1f} of 5 from {n} review"
        words += "s" if n != 1 else ""
        if v.hire_again_share is not None:
            words += f", {round(v.hire_again_share)}% would hire again"
        if v.latest:
            words += f", latest {v.latest:%B %Y}"
        out.lines.append(Line(words, _url("vendor_review_vendor", v.pk, request=request)))
    if not out.lines:
        what = " for " + ", ".join(t.name for t in trades) if trades else ""
        out.lines.append(Line(f"No resident has published a review{what} yet."))
    if len(found) > MAX_LINES:
        out.lines.append(Line("More are on Vendor reviews.", more=True))
    out.lines.append(Line(VENDOR_NOTE, by_text=""))  # a text opens with it
    out.link = _link("Open Vendor reviews", "vendor_reviews", request)
    return out


# --- Board answers ----------------------------------------------------------------------


def _arc_queue(user, request) -> Mine | None:
    from arc.models import ArcRequest

    if not policy.can(user, "arc.view_all"):
        return None
    rows = [
        r
        for r in ArcRequest.objects.for_user(user).filter(state__in=OPEN_ARC).order_by("created_at")
        if not r.conflict_of_interest(user)  # recused: not this member's to read about here
    ]
    out = Mine("arc_queue", "Architectural requests in progress", board=True)
    for r in rows[:MAX_LINES]:
        out.lines.append(_arc_line(r, request))
    if not rows:
        out.lines.append(Line("No architectural request is in progress."))
    elif len(rows) > MAX_LINES:
        out.lines.append(Line(f"{len(rows) - MAX_LINES} more on the Architectural requests page."))
    out.link = _link("Open Architectural requests", "arc_list", request)
    return out


def _waiting(user, request) -> Mine | None:
    from core import my_items

    if request is None:
        return None
    items = my_items.on_side(my_items.items_for_request(request), my_items.BOARD_SIDE)
    out = Mine("waiting", "Waiting for you", board=True)
    for i in items[:MAX_LINES]:
        out.lines.append(Line(f"{i.title}: {i.detail}" if i.detail else i.title, i.url))
    if not items:
        out.lines.append(Line("Nothing is waiting for you."))
    elif len(items) > MAX_LINES:
        out.lines.append(Line(f"{len(items) - MAX_LINES} more in My items."))
    out.link = _link("Open My items", "my_items", request)
    return out


def _board(user, request) -> Mine | None:
    """The current board and its officers, as Board and committees shows them to everyone."""
    from community.services import board_members_public

    if not policy.can(user, "board_committees.view"):
        return None
    out = Mine("board", "The board")
    for row in board_members_public(actor=user)[: MAX_LINES * 2]:
        offices = ", ".join(row["offices"])
        out.lines.append(Line(f"{row['name']}: {offices}" if offices else row["name"]))
    if not out.lines:
        out.lines.append(Line("No board members are recorded yet."))
    out.link = _link("Open Board and committees", "board_and_committees", request)
    return out


# What the board's view of these adds (executive sessions, motions, the board's target) isn't
# for everyone in the member's home either.
_TWO_VIEWS = (
    *("next_meeting", "events", "decisions", "funds", "budget_status"),
    *("announcements", "open_votes"),  # the board's own ones are listed in either mode
)


# Where nothing board-only, committee-only or from an executive session may show: the answers
# that every owner gets the same way.
COMMUNITY = ("next_meeting", "events", "announcements", "decisions", "open_votes", "vendors")
COMMUNITY += ("funds", "budget_status", "board")
# The person's own, of each home on their account.
OF_A_HOME = frozenset(
    {"balance", "next_payment", "my_payments", "my_home", "my_violations", "my_arc", "my_requests"}
    | {"statement_delivery"}
)
# What a text to the person's own phone may say (D-SMS-HELPER, owner 2027-01-02: "The purpose is
# to be able to get info, not links"). Any other kind is a link to sign in; a new one too.
TEXTED = frozenset(COMMUNITY) | OF_A_HOME


def _by_text(intent: str, user, question: str) -> Mine | None:
    """``answer`` for a text: what the person sees as a homeowner, and of the community's
    records only what every owner can see. A kind that isn't texted has the page's link and no
    lines, for someone the page is open to."""
    if intent in TEXTED:
        if intent in _OWNERS_ONLY:
            return _OWNERS_ONLY[intent](user, None, question, owners_only=True)
        return _answer(intent, user, None, question, False)
    if intent == "waiting":
        return Mine(intent, "Waiting for you", link=_link("Open My items", "my_items"))
    if intent == "home":  # one home by its lot or address: never by text, whoever asks
        return Mine(intent, "One home")
    if intent in BOARD_NEEDS:
        permission, page = BOARD_NEEDS[intent]
        link = _link("", page)
        if not policy.can(user, permission) or link is None:
            return None
        return Mine(intent, "For the board", link=link, board=True)
    found = _answer(intent, user, None, question, False)
    if found is not None and found.link is not None:
        found.lines = []
    return found


def _lookup(name: str):
    def read(*args, **kw):
        from community import assistant_lookups

        return getattr(assistant_lookups, name)(*args, **kw)

    return read


_OWNERS_ONLY = {k: _lookup(k) for k in ("events", "announcements", "decisions", "open_votes")}


def answer(
    intent: str, user, request=None, question: str = "", *, by_text: bool = False
) -> Mine | None:
    """The portal's own answer for ``intent``, or None when it doesn't apply to
    this person here (no permission, or a board question in the homeowner
    view). Only reads, so each setting is read once, as on a page (D-SPEED-SHARED)."""
    from core import request_cache

    with request_cache.reading():
        if by_text:
            return _by_text(intent, user, question)
        board = board_side(user, request)
        out = _answer(intent, user, request, question, board)
    if out is not None and intent in _TWO_VIEWS and (board or _has_two_sides(user)):
        out.board = True
    return out


def _has_two_sides(user) -> bool:
    from core import navigation

    roles = policy.roles_for(user)
    return navigation.has_toggle(roles.groups) or bool(roles.committee_ids)


def _answer(intent: str, user, request, question: str, board: bool) -> Mine | None:
    if intent == "balance":
        return _balance(user, request)
    if intent == "statement":
        return _statement(user, request)
    if intent == "payment_method":
        return _payment_method(user, request)
    if intent == "statement_delivery":
        return _statement_delivery(user, request)
    if intent == "my_home":
        return _my_home(user, request)
    if intent == "next_payment":
        return _next_payment(user, request)
    if intent == "board":
        return _board(user, request)
    if intent == "vendors":
        return _vendors(user, request, question)
    if intent == "my_arc":
        return _my_arc(user, request)
    if intent == "my_open_arc":
        return _my_arc(user, request, open_only=True)
    if intent == "my_requests":
        return _my_requests(user, request, question)
    if intent == "next_meeting":
        return _next_meeting(user, request, board=board, question=question)
    from community import assistant_board, assistant_lookups

    if intent == "waiting" and not board:
        return assistant_lookups.to_do(user, request)
    if intent in BOARD_INTENTS:
        if not board:
            return None
        if intent == "arc_queue":
            return _arc_queue(user, request)
        if intent == "waiting":
            return _waiting(user, request)
        return assistant_board.ANSWERS[intent](user, request, question)
    if intent in assistant_lookups.TWO_VIEWS:
        return assistant_lookups.TWO_VIEWS[intent](user, request, question, board=board)
    if intent in assistant_lookups.ANSWERS:
        return assistant_lookups.ANSWERS[intent](user, request, question)
    return None


def about_assessments(question: str) -> bool:
    return bool(ASSESSMENTS.search(question or ""))


def budget_sets(user, request=None) -> Mine | None:
    """What the dues schedule sets per home this month (and from the next scheduled change,
    whatever month it starts): the community's figure, never a home's, for anyone who
    may see the owners' budget page. Never goes to the AI."""
    from core import features
    from ledger import services

    # Only while owners are shown the budget (Aikido PR 226): the Budget and money page can be
    # on for its other parts with the budget itself switched off.
    if not features.enabled("owner_budget", request):
        return None
    if not policy.can(user, "budget.view_owner"):
        return None
    today = timezone.localdate()
    now = services.monthly_assessment_cents(today)
    if not now:
        return None
    out = Mine("budget", "What the budget sets")
    out.lines.append(Line(f"This month's assessment is {_money(now)} per home."))
    # The next scheduled change, whatever month it starts (release review BUG-002).
    from ledger import dues

    change = dues.next_change(today)
    if change is not None:
        later = services.monthly_assessment_cents(change["month"])
        if later and later != now:
            out.lines.append(Line(f"From {_day(change['month'])}: {_money(later)} per home."))
    out.link = _link("Open Budget and money", "owner_budget", request)
    return out
