"""Owner help (D73): "How it works" pages that read today's rules, the
board's own words on each, the guide to the menu, and where a new login goes
after the sign-up steps.

The association is self-managed, so every "how do I..." lands on a volunteer
board member. These pages answer the common ones in plain words, with the
numbers read from the governing rules (community.rules) every time a page is
drawn, so they are never out of date, and each number carries its citation.

Nothing here decides access: each topic names the permissions that may open
it (any one of them), and the views and the search provider
(community.help_search) check them. The board's text is stored append-only
(``HelpText``) and rendered by ``render_text``: escaped first, then a small
markdown subset (paragraphs, "- " lists, "## " headings, **bold**, and links
to https:// or portal paths). Raw HTML is never passed through.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from django.db import transaction
from django.urls import NoReverseMatch, reverse
from django.utils.html import escape
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.safestring import mark_safe

from community.terms import term_text
from core import policy
from operations import standing
from operations.standing_specs import LATE_FEES

FEATURE = "owner_help"
MAX_TEXT = 5000


class HelpError(ValueError):
    pass


@dataclass
class Section:
    heading: str
    paras: list[str] = field(default_factory=list)
    items: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Topic:
    slug: str
    title: str  # the page's <h1> (docs/glossary.md)
    summary: str  # one line on the Help page and in search
    permissions: tuple[str, ...]  # any one opens the page
    # The owner's section page for this topic: (label, url name with query).
    section: tuple[str, str]
    # The board's section page, for staff without a home.
    staff_section: tuple[str, str] | None = None
    # An optional feature that must be on (else the topic is hidden).
    feature: str = ""
    # The kind of owner request "Ask the board" preselects from this page.
    ask_about: str = "general"


TOPICS: list[Topic] = [
    Topic(
        "paying",
        "How paying works",
        "The monthly {term}, when it is due, late fees, ways to pay and your statements.",
        ("ledger.view_own", "finance.view"),
        ("My account", "my_account"),
        ("Owner accounts", "ledger_home"),
        ask_about="billing",
    ),
    Topic(
        "architectural-review",
        "How architectural review works",
        "Asking to change the outside of your home: the steps, what you do at each and the "
        "deadlines.",
        ("arc.submit", "lot.view_own", "arc.view_all"),
        ("Home change requests (ARC)", "arc_list?mine=1"),
        ("ARC review queue", "arc_list"),
    ),
    Topic(
        "violations",
        "How violation notices work",
        "What a notice about your home means, the time to fix it, responding and hearings.",
        ("lot.view_own", "violation.view_all"),
        ("Violation notices", "violations?mine=1"),
        ("Violations", "violations"),
        feature="violations",
    ),
    Topic(
        "voting-and-meetings",
        "How voting and meetings work",
        "Meeting notices, formal votes and elections, proxies, and surveys.",
        ("vote.view", "meeting.view"),
        ("Votes and surveys", "voting"),
    ),
    Topic(
        "requests",
        "How requests work",
        "Asking the board a question or reporting a problem, and asking to see the "
        "association's records.",
        ("request.view_own", "request.manage", "records_request.submit"),
        ("My requests", "requests?mine=1"),
        ("Inbox", "inbox"),
    ),
    # Owner, 2026-12-04 (0.72.0): community events and the social committee.
    Topic(
        "community-events",
        "Community events and the social committee",
        "Social events, RSVPs, the bring list, messages to the social committee, and how its "
        "members run events.",
        ("calendar.view",),
        ("Calendar", "calendar"),
        feature="calendar",
    ),
    # Owner, 2026-12-01: moving owners' payments to the portal at go-live.
    Topic(
        "switching-to-the-portal",
        "Switching to the portal",
        "Moving your payments to the portal: set up the new way first, then stop the old one.",
        ("ledger.view_own", "finance.view"),
        ("My account", "my_account"),
        ("Owner accounts", "ledger_home"),
        ask_about="billing",
    ),
]
BY_SLUG = {t.slug: t for t in TOPICS}


# --- Who may open what -------------------------------------------------------------------


def enabled(request=None) -> bool:
    from core import features

    return features.enabled(FEATURE, request)


def may_open(user, topic: Topic, request=None) -> bool:
    from core import features

    if not policy.can(user, "help.view"):
        return False
    if topic.feature and not features.enabled(topic.feature, request):
        return False
    return any(policy.can(user, p) for p in topic.permissions)


def topics_for(user, request=None) -> list[Topic]:
    return [t for t in TOPICS if may_open(user, t, request)]


def _url(name: str) -> str | None:
    base, _, query = name.partition("?")
    try:
        return reverse(base) + (f"?{query}" if query else "")
    except NoReverseMatch:
        return None


_STAFF = frozenset({policy.BOARD, policy.MANAGER, policy.AUDITOR, policy.ARC_REVIEWER})


def section_link(user, topic: Topic, request=None) -> tuple[str, str] | None:
    """(label, url) of the section page this topic explains, for this person:
    the owner's page when they have a home, else the board's."""
    from core import features

    groups = policy.roles_for(user).groups
    choices = []
    if groups & policy.RESIDENTS:
        choices.append(topic.section)
    if topic.staff_section and groups & _STAFF:
        choices.append(topic.staff_section)
    from core import navigation

    # The menu's own permission for that page: an authorized or view-only
    # contact is a resident but may not open "My home improvement requests"
    # (arc.submit is the owner's), so they are not sent there.
    menu_perms = {name: perm for _t, items in navigation.SECTIONS for _l, name, _i, perm in items}
    menu_perms.update(navigation.PAGE_PERMISSIONS)
    for label, name in choices:
        if not features.url_name_enabled(name.partition("?")[0], request):
            continue
        perm = navigation.entry_permission(request, name, menu_perms.get(name))
        if perm not in (None, navigation.HUB, navigation.SECTION_HUB) and not navigation.allowed(
            groups, perm
        ):
            continue
        url = _url(name)
        if url:
            return label, url
    return None


def association_address() -> list[str]:
    """Where someone who can't ask on the portal (a former owner) writes to: the
    association's name and mailing address, no phone number (owner 2026-12-03); empty
    while the board has recorded no address."""
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    lines = [line.strip() for line in (profile.remit_to or "").splitlines() if line.strip()]
    name = (profile.legal_name or "").strip()
    return [name, *lines] if name and lines else lines


def ask_url(topic: Topic | None = None) -> str:
    url = reverse("ask_board")
    if topic and topic.ask_about != "general":
        url += f"?about={topic.ask_about}"
    return url


# --- Reading the rules --------------------------------------------------------------------


def _cite(citation: str) -> str:
    return f" ({citation})" if citation else ""


def _rule(key: str):
    from community.rules import rule_with_citation

    value, citation = rule_with_citation(key)
    return value, _cite(citation)


def _money(cents) -> str:
    from core.money import format_cents

    return format_cents(cents)


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _days(n: int) -> str:
    return f"{n} day{'' if n == 1 else 's'}"


NOT_SET = "The board has not recorded this yet; ask the board if you need it."


def _grace_now() -> str:
    """The go-live grace period in one paragraph while it has not ended (#654): the late
    fee and notices below it don't apply yet."""
    from django.utils import timezone

    from ledger import go_live

    w = go_live.window()
    if w is None or timezone.localdate() > w[1]:
        return ""
    start, end = (f"{d:%B} {d.day}, {d.year}" for d in w[:2])
    if go_live.covers_all():
        return (
            f"No late fees while you switch to the portal: from {start} to {end}{_cite(w[2])} "
            "nothing you owe carries a late fee or interest, and no overdue reminder or notice "
            "goes out. The rules below apply after that."
        )
    return (
        f"A balance owed before {start} carries no late fee or interest and gets no notice "
        f"until {end}{_cite(w[2])}. The rules below apply to new charges."
    )


def _paying(request=None) -> list[Section]:
    out = []
    from ledger.services import dues_current_with_citation, dues_next_change

    amount, amount_cite = dues_current_with_citation()  # in effect today (D149)
    amount_cite = _cite(amount_cite)
    change = dues_next_change()
    due_day, due_cite = _rule("dues.due_day")
    first = Section(term_text("Your {term}"))
    if amount:
        first.paras.append(
            term_text("The {term} is ") + f"{_money(amount)} a month for every home{amount_cite}."
        )
        if change:
            first.paras.append(
                f"From {change['month']:%B %Y} it is {_money(change['amount_cents'])} a month"
                f"{_cite(change['citation'])}."
            )
    else:
        first.paras.append(term_text("The monthly {term}: ") + NOT_SET)
    if due_day:
        first.paras.append(f"It is due on the {_ordinal(int(due_day))} of each month{due_cite}.")
    first.paras.append(
        term_text(
            "Each month's {term} appears on My account as its own charge, named "
            "\N{LEFT DOUBLE QUOTATION MARK}{Term} \N{EN DASH} <month>"
            "\N{RIGHT DOUBLE QUOTATION MARK}, with what is still unpaid on it."
        )
    )
    out.append(first)

    late = Section("If a payment is late")
    grace, grace_cite = _rule("late_fee.grace_days")
    fee, fee_cite = _rule("late_fee.cents")
    fee = fee if fee_cite else None  # none is owed without the board's resolution
    auto = standing.shown(LATE_FEES) is not None
    notice, notice_cite = _rule("collections.notice_days")
    if grace is not None:
        late.paras.append(
            f"A payment is late once it is more than {_days(grace)} past the due date{grace_cite}."
        )
    if fee:
        how = (
            "It is added automatically after that grace period."
            if auto
            else "The board reviews the list of late accounts before adding it."
        )
        late.paras.append(f"A late fee of {_money(fee)} is charged for each late month{fee_cite}.")
        late.paras.append(how)
    else:
        late.paras.append("Late fee: " + NOT_SET)
    if now := _grace_now():
        late.paras.insert(0, now)
    if notice:
        late.paras.append(
            "If an account stays behind, the board sends a written notice giving "
            f"{_days(notice)} to bring it up to date{notice_cite}. Ask the board early if "
            "you need a payment plan: it is easier for everyone."
        )
    # 0.55.0: the board's collection policy, step by step, the same for every home.
    first_days, first_cite = _rule("collections.first_notice_days")
    if first_days is not None:
        steps = []
        for key, words in (
            ("collections.reminder_days", "a reminder email"),
            ("collections.first_notice_days", "a first written notice"),
            ("collections.second_notice_days", "a second notice"),
            ("collections.final_notice_days", "a final notice"),
            ("collections.refer_days", "the board may refer the account to its attorney"),
        ):
            days, _step_cite = _rule(key)
            if days is not None:
                steps.append(f"{words} at {_days(days)} past due")
        late.paras.append(
            "The association follows the same collection policy for every home"
            f"{first_cite}: " + "; ".join(steps) + ". A payment plan kept up to date pauses it. "
            "Notices are mailed; if you chose email for notices, statements and letters on My "
            "profile, you also get a copy by email the same day."
        )
    returned_fee, returned_cite = _rule("collections.returned_check_fee_cents")
    if returned_fee:
        late.paras.append(
            f"If your bank returns a check unpaid, the payment comes off your account and a "
            f"returned-check fee of {_money(returned_fee)} is charged{returned_cite}."
        )
    mailing_cost, mailing_cite = _rule("collections.mailing_costs_chargeable")
    if mailing_cost and mailing_cite:
        late.paras.append(
            "The cost of mailing a collection notice (printing and postage, or certified mail "
            f"where the notice says so) is added to your account{mailing_cite}."
        )
    order, order_cite = _rule("ledger.assessments_before_fees")
    late.paras.append(
        term_text("Payments pay {terms} first (oldest first), then late fees and other charges")
        + f"{order_cite}."
        if order
        else term_text(
            "Each payment pays interest first, then late fees, then collection costs, then the "
            "oldest open charge (68 Pa.C.S. § 5315(i)). When you pay the month's {terms} in full "
            "and an older fee takes part of the money, there is no new late fee."
        )
    )
    out.append(late)

    ways = Section("Ways to pay")
    from payments.services import online_payments_enabled, surcharge_bp

    if online_payments_enabled(request):
        from community.rules import bp_display
        from payments.services import surcharge_applies

        bp = surcharge_bp()
        card = (
            f"or by credit card with a surcharge of up to {bp_display(bp)}% (never more than "
            "the association's cost of accepting the card), shown before you pay"
            if surcharge_applies()
            else "or by credit card"
        )
        # Online first (owner 2026-12-04): the quickest way, then autopay;
        # a check last and only while checks are accepted. Before the portal
        # takes any money, the day it starts (#468 SIR-504).
        from ledger.go_live import online_from

        ways.paras.append(
            f"The quickest way to pay{online_from()} is online: open My account and use Make "
            f"a payment. Pay from your bank account or with a debit card with no fee, {card}. "
            "Payment happens on a secure payment page; the portal never sees your card or bank "
            "numbers."
        )
    from payments.autopay import autopay_enabled, review_cents
    from payments.services import check_fee_words, checks_accepted

    if autopay_enabled(request):
        ways.paras.append(
            term_text(
                "Automatic payments: on My account, choose Set up monthly autopay to have each "
                "month's {term} paid on its due day, or Set up annual autopay to pay the next "
                "twelve months once a year. Late fees and fines are never added to it; if you owe "
                + ("an older month or fee" if not order else "an older month")
                + ", the money pays that first. "
                "Special assessment installments are paid only if you include them in monthly "
                "autopay. Upcoming charges on My account marks which charges autopay pays and "
                "which you pay yourself. You can turn it off at any time, and it ends when the "
                "home is sold."
            )
        )
        ways.items.append(
            f"An automatic payment above {_money(review_cents())} waits until a board member "
            "who does not pay for your home approves it."
        )
    if checks_accepted(request):
        # "Paying by check?" only beside online payment (0.67.0, WP-HOME-001).
        ways.paras.append(
            (
                ("Paying by check? " if online_payments_enabled(request) else "Pay by check: ")
                + "How to pay on My account and your statement say who to make it out to and "
                "where to send it. "
                + check_fee_words()  # D-FEES (Aikido PR 210): the fee where checks are explained
            ).strip()
        )
    out.append(ways)

    statements = Section("Statements")
    statements.paras.append(
        term_text(
            "When the month's {term} is posted, your statement comes the way you chose on My "
            "profile for notices, statements and letters: by email, with the amount due and "
            "the statement as a PDF, or on paper by mail. One choice covers everything. My "
            "account always has your statement and every charge and payment."
        )
    )
    out.append(statements)

    # Transfer to new owner (owner 2026-12-01): what a sale means for the account.
    selling = Section("When you sell your home")
    selling.paras.append(
        "When the board records the sale, your access to the home in the portal ends on the "
        "transfer date and automatic payments stop. The new owners get an account of their "
        "own; nothing after the sale is charged to yours."
    )
    selling.items += [
        "You are told by email if you chose email for notices, statements and letters, "
        "otherwise by mail.",
        "With a portal login you can still sign in afterwards: My history shows your "
        "statements and requests from your time as an owner, read only, and your final "
        "statement to download.",
        "A credit left on your account is refunded by the board.",
    ]
    out.append(selling)
    return out


def _arc(request=None) -> list[Section]:
    from arc.models import ArcState

    labels = dict(ArcState.choices)
    complete, complete_cite = _rule("arc.completeness_days")
    review, review_cite = _rule("arc.review_days")
    deemed, deemed_cite = _rule("arc.deemed_approval")
    appeal, appeal_cite = _rule("arc.appeal_days")
    neighbors, neighbors_cite = _rule("arc.signoff_respond_days")
    intro = Section("When you need approval")
    intro.paras.append(
        "Most changes to the outside of a home (fences, sheds, decks, paint colors, solar "
        "panels, trees and the like) need the Architectural Review Committee's approval "
        "before work starts. Each type of project lists what to include: plans, photos, "
        "colors or a contractor's quote."
    )
    steps = Section("The steps, and what you do at each")
    steps.items.append(
        f"{labels['draft']}: describe the project on Home change requests (ARC) and "
        "add plans or photos. Nothing is sent until you send it."
    )
    neighbor_line = (
        f"{labels['neighbors']}: if the project needs them, your neighbors are asked to "
        "confirm they have seen it"
    )
    if neighbors:
        neighbor_line += f", within {_days(neighbors)}{neighbors_cite}"
    steps.items.append(
        neighbor_line + ". An acknowledgment never decides the request; the review starts by "
        "itself once none are waiting."
    )
    steps.items.append(
        "Checked for completeness: the request is checked for everything it needs"
        + (f", within {_days(complete)}{complete_cite}" if complete else "")
        + ". If something is missing you are asked for it, and the committee's review period "
        "starts once it is complete."
    )
    review_line = f"{labels['in_review']}: the committee decides"
    if review:
        review_line += f" within {_days(review)} of the request being complete{review_cite}"
    review_line += "."
    if deemed:
        review_line += (
            " If no decision is made in that time, the request is approved automatically"
            f"{deemed_cite}. If you uploaded a township permit, a committee member still checks "
            "it before you may start."
        )
    steps.items.append(review_line)
    steps.items.append(
        f"Decision: {labels['approved']}, {labels['approved_with_conditions'].lower()} or "
        f"{labels['denied'].lower()}, with a letter that cites the governing section. Follow "
        "any conditions when you do the work."
    )
    steps.items.append(
        "Acknowledge: after an approval, the request's page shows \u201cAbout this "
        "approval\u201d under your project's description. Read it, check the box and press "
        "Acknowledge Approval. "
        "Once you acknowledge, you may start the work as approved."
    )
    if appeal:
        steps.items.append(
            f"Appeal: if you disagree with a denial or with conditions, you may appeal within "
            f"{_days(appeal)} of the decision{appeal_cite}. The board decides the appeal. "
            "A plain approval has nothing to appeal."
        )
    else:
        steps.items.append(
            "Appeal: if you disagree with a denial or with conditions, appeal to the board on "
            "the request's page."
        )
    steps.items.append(f"{labels['completed']}: tell the board when the work is finished.")
    tips = Section("Good to know")
    tips.paras.append(
        "Reviewers who live next door, or whose home is affected, take no part in your "
        "review. Every version of what you send is kept."
    )
    if not (complete and review):
        tips.paras.append("Review deadlines: " + NOT_SET)
    return [intro, steps, tips]


def _violations(request=None) -> list[Section]:
    cure, cure_cite = _rule("violation.cure_days")
    hearing, hearing_cite = _rule("violation.hearing_notice_days")
    notice = Section("The notice")
    notice.paras.append(
        "If something at a home seems to break the covenants or rules, the board sends the "
        "owners a notice saying what it is and which rule it is under. It appears on My "
        "violations and, if you chose it, by email or mail."
    )
    fix = Section("Fixing it")
    if cure:
        fix.paras.append(
            f"You normally have {_days(cure)} to fix it{cure_cite}; the notice gives the "
            "date (“Fix by”)."
        )
    else:
        fix.paras.append("Time to fix it: the notice gives the date. " + NOT_SET)
    fix.paras.append(
        "Once it is fixed, say so on the notice's page (a photo helps). The board marks it cured."
    )
    respond = Section("Responding and hearings")
    respond.paras.append(
        "If you think the notice is wrong, or need more time, reply on the notice's page. "
        "You may ask for a hearing before the board"
        + (f"; you get at least {_days(hearing)} notice of it{hearing_cite}" if hearing else "")
        + "."
    )
    respond.paras.append(
        "After hearing from you the board decides: cured, dismissed or upheld. You are told "
        "the decision in writing."
    )
    fines = Section("Fines")
    fines.paras.append(
        "The portal does not charge fines. Any fine follows the governing documents and only "
        "after you have had the chance to be heard, and the board tells you in writing."
    )
    return [notice, fix, respond, fines]


def _voting(request=None) -> list[Section]:
    from core import features

    out = []
    notice, notice_cite = _rule("meeting.owner_notice_days")
    meetings = Section("Meetings")
    meetings.paras.append(
        "Meetings are on the Calendar with the place, or a link to join online, and the "
        "agenda."
        + (
            f" Owners get at least {_days(notice)} notice of an owners' meeting{notice_cite}."
            if notice
            else ""
        )
        + " Minutes appear on the meeting's page once the board approves them."
    )
    out.append(meetings)
    if features.enabled("votes", request) or features.enabled("elections", request):
        quorum, quorum_cite = _rule("vote.quorum_percent")
        passing, pass_cite = _rule("vote.pass_percent")
        days, days_cite = _rule("vote.min_open_days")
        turnout, _ = _rule("vote.show_turnout_to_owners")
        votes = Section("Formal votes and elections")
        votes.items.append(
            "One ballot per home. Owners on the deed vote; if a home has several owners, any "
            "one of them may cast its ballot."
        )
        if quorum:
            votes.items.append(f"Quorum: {quorum}% of homes must vote{quorum_cite}.")
        if passing:
            votes.items.append(
                f"A vote passes with {passing}% of the votes cast{pass_cite}, unless the "
                "governing documents need more for that question."
            )
        if days:
            votes.items.append(
                f"Voting stays open at least {_days(days)}{days_cite} and closes by itself "
                "at the deadline. Homes that have not voted get a reminder about two days "
                "before."
            )
        votes.items.append(
            "Nobody sees how the votes are going until voting closes. Secret ballots are kept "
            "apart from who voted."
            + (" While voting is open you can see how many homes have voted." if turnout else "")
        )
        votes.items.append(
            "Can't take part? Give a proxy from the meeting's page: someone who votes for "
            "your home at that meeting."
        )
        out.append(votes)
    if features.enabled("surveys", request):
        surveys = Section("Surveys")
        surveys.paras.append(
            "Surveys are the board asking your views. They are not votes and decide nothing; "
            "anonymous ones keep your answers apart from your name."
        )
        out.append(surveys)
    return out


def _requests(request=None) -> list[Section]:
    from core import features
    from operations.models import RequestType

    ask = Section("Asking the board")
    ask.paras.append(
        "Use Ask the board (on every help page and the Help menu) for a question, a billing "
        "query, something that needs fixing or a problem in a common area. Choose the type, "
        "say what it is about and add a photo if it helps."
    )
    for value, label in RequestType.choices:
        days, cite = _rule(f"request.sla_days.{value}")
        if days:
            ask.items.append(
                f"{label}: the board aims to reply within {days} business "
                f"day{'' if days == 1 else 's'}{cite}."
            )
    ask.paras.append(
        "Replies come on the request's page and you get an email with a link. If the board "
        "needs more from you, it asks in that conversation; answer there. Once the board "
        "replies, the request shows In progress."
    )
    out = [ask]
    from comms.inbox_ui import published_topics

    topics = published_topics()
    if topics:
        # 0.70.0: the association inbox's topic addresses.
        mail = Section("Emailing the association")
        mail.paras.append(
            "You can also write to the association by email. Use the address for your topic "
            "so it reaches the right people:"
        )
        for address, what in topics:
            mail.items.append(f"{address}: {what}")
        mail.paras.append(
            "An email is read by the board and the manager and becomes part of a request when "
            "they sort it. An email can't approve, vote, pay or change your details: do those "
            "on the portal. Replies to the portal's own emails go straight to their request."
        )
        out.append(mail)
    who = Section("Who can ask")
    who.paras.append(
        "Owners, household members and tenants can ask. View-only contacts read the "
        "requests on the account they follow; an owner or household member asks for them."
    )
    out.append(who)
    if features.enabled("records_requests", request):
        days, cite = _rule("records.response_days")
        records = Section("Seeing the association's records")
        records.paras.append(
            "Pennsylvania law lets owners inspect the association's records. Ask on My "
            "records requests, saying which records you want to see."
            + (f" The board responds within {_days(days)}{cite}." if days else "")
        )
        out.append(records)
    return out


def _switching(request=None) -> list[Section]:
    """Switching to the portal (owner, 2026-12-01): set up the new way to pay
    first, then stop the old one. Labels are the ones My account shows
    (templates/payments/_make_payment.html, payments/hub.py)."""
    from payments.autopay import autopay_enabled
    from payments.services import check_fee_words, checks_accepted, online_payments_enabled

    out = []
    online = online_payments_enabled(request)
    autopay = online and autopay_enabled(request)
    order = Section("First set up the new way, then stop the old one")
    order.paras.append(
        "Set up your new way to pay on the portal before you stop the old one, so no month "
        "is missed. Then stop the old payment the same week, so you never pay twice. If you "
        "do pay twice, nothing is lost: the extra is a credit on your account that pays the "
        "next charges."
    )
    from ledger.go_live import before_first_charge, online_from

    if online and before_first_charge():
        order.paras.append(
            f"The portal takes payments{online_from()}. Pay what is due before that day the way "
            "you do today, and stop the old payment after the last one before it."
        )
    out.append(order)

    if online:
        pay = Section("Paying on the portal")
        pay.items.append(
            f"To pay once{online_from()}: open My account, choose Make a one-time payment, "
            "type the amount and choose Next: choose how to pay. You pay on a secure "
            "payment page; the portal never sees your card or bank numbers."
        )
        if autopay:
            pay.items.append(
                term_text(
                    "To pay automatically: on My account choose Set up monthly autopay (each "
                    "month's {term} on its due day) or Set up annual autopay (once a year)."
                )
            )
            pay.items.append(
                "To turn automatic payments off: on My account open your autopay (the button "
                'reads "Monthly autopay: on (change or stop)" or "Annual autopay: on (change '
                'or stop)") and choose Turn off automatic payments. From the other schedule, '
                'the link "Change the payment method or turn automatic payments off" takes you '
                "there."
            )
        out.append(pay)

    bank = Section("If your bank pays the association (bank bill pay)")
    bank.items.append(
        "Sign in to your bank's website or app and open Bill pay (some banks call it Pay bills)."
    )
    bank.items.append(
        "Find the association as a payee and cancel or delete the scheduled or recurring "
        "payment, or end it after the last payment you want it to make."
    )
    if checks_accepted(request):
        bank.items.append(
            "If you would rather keep bank bill pay, change the payee's mailing address to the "
            "one on your statement and put your account number in the memo."
        )
    bank.items.append("Keep the confirmation your bank gives you.")
    out.append(bank)

    old = Section("Drafts by the old management company")
    old.paras.append(
        "The association stops any automatic draft the old management company set up; you do "
        "not need to do anything. If a draft for the association still comes out of your bank "
        "account after the portal goes live, tell the board (Ask the board, Billing question) "
        "with the date and amount: it will be refunded to you or credited to your account."
    )
    out.append(old)

    card = Section("A card saved with the old company")
    card.paras.append(
        "A card you saved with the old management company is not moved to the portal: card "
        "numbers are never copied. If you want to pay by card, add it on the portal when you "
        "pay or set up autopay. You may also ask your card company to stop any recurring "
        "charge from the old company."
    )
    out.append(card)

    if checks_accepted(request):
        checks = Section("Paying by check")
        checks.paras.append(
            (
                "Checks are still accepted, though paying online is quicker: My account and your "
                "statement say who to make it out to and where to send it. Write your account "
                "number on the check. " + check_fee_words()
            ).strip()
        )
        out.append(checks)

    from ledger import go_live

    w = go_live.window()
    if w is not None and go_live.covers_all():
        grace = Section("No late fees while you switch")
        grace.paras.append(
            f"From {w[0]:%B} {w[0].day}, {w[0].year} to {w[1]:%B} {w[1].day}, {w[1].year}"
            f"{_cite(w[2])}, nothing you owe carries a late fee or interest and no overdue "
            "reminder or notice goes out, including the monthly charges made in that time. "
            "Charges are still due on their usual dates, so please pay as usual, or ask the "
            "board about a payment plan."
        )
        out.append(grace)
    elif w is not None:
        grace = Section("If you owe a balance from before")
        grace.paras.append(
            f"A balance owed before {w[0]:%B} {w[0].day}, {w[0].year} carries no late fee or "
            f"interest and gets no collection notice until {w[1]:%B} {w[1].day}, {w[1].year}"
            f"{_cite(w[2])}. New charges are due as usual. Pay the old balance when you can, "
            "or ask the board about a payment plan."
        )
        out.append(grace)
    return out


def _events(request=None) -> list[Section]:
    """Community events and the social committee (owner 2026-12-04)."""
    return [
        Section(
            "Social events",
            [
                "Events marked Social on the calendar are run by the social committee, a group "
                "of owner volunteers the board appointed. Its members add, change and cancel "
                "their events and announce them without waiting for the board.",
            ],
            [
                "RSVP on the event's page for your household: Going, Maybe or Not going for "
                "you and for everyone else on your home's record (every owner, whatever the "
                "deed says about how you own it, and the account's authorized contacts), "
                "whether or not they use the portal, and how many others are coming (adults "
                "and teens, kids 5-12, under 5; numbers only, no names). Anyone in the home "
                "can change the answers; someone with a portal login gets an email. A full "
                "event says so.",
                "If an event is canceled, everyone who said Going gets an email.",
                "Our community (a button on your home page, and in the Community menu) lists "
                "the next few weeks' events and meetings, with RSVP and What to bring links "
                "where an event has them, beside the committees and what is open to vote on.",
            ],
        ),
        Section(
            "The bring list",
            [
                "Each social event can have a sign-up sheet: the items the committee asked for, "
                "how many, and who is bringing them. Choose how many and I'll bring; everyone "
                'who can see the event sees the names. Choose "I\'ll bring something else" for '
                "anything not on the sheet.",
            ],
            [
                "You can change or remove your own line until the event starts.",
                "If you told a committee member you would bring something, they may add it for "
                'you. The list then shows "added by" them, and you can still change or remove it.',
                "Nobody else can add a line in your name.",
                "The committee may ask your home to bring something. You get an email and it "
                "shows under For you to do on your home page and on the event's page, under "
                "What to bring. Anyone in your home can Accept it, change how many or the "
                "note, or Decline it; a decline takes it off the list and tells the committee.",
            ],
        ),
        Section(
            "Writing to the committee",
            [
                'Emails from the committee show its own name, for example "Oak Creek Social '
                "Committee\", from the association's usual address. Replies go to the committee, "
                "not the board. You can also use Message the committee on an event's page.",
                "You, the committee's members, and the board, the manager and the auditor (who "
                "oversee the committees) see that conversation. Questions for the board go "
                "through a request.",
            ],
        ),
        Section(
            "For committee members",
            [],
            [
                "Your committee page has Community events: New community event adds one to "
                "everyone's calendar. On the event's page add a sign-up sheet of items to bring "
                "(Add a sign-up sheet, then Add item), ask a home to bring something (Ask a "
                "home to bring something: the owner is emailed, and you are emailed if they "
                "decline), set the RSVP limit and when answers "
                "close, add volunteer slots, then Announce it. Print list and the head count's "
                "Print give you paper copies for the day.",
                "Book a common area for the event on Common area bookings and choose the "
                "committee: it does not count against your home's monthly limit.",
                "The committee cannot approve spending. Any contract, purchase or fee the "
                "association pays goes to the board first; claim back something you paid with "
                "an expense claim. Spending shows the committee's budget line.",
                "Propose a sender name for the committee's emails; the board decides. It may not "
                "contain Board or Manager.",
            ],
        ),
    ]


BUILDERS = {
    "community-events": _events,
    "paying": _paying,
    "switching-to-the-portal": _switching,
    "architectural-review": _arc,
    "violations": _violations,
    "voting-and-meetings": _voting,
    "requests": _requests,
}


def sections(topic: Topic, request=None) -> list[Section]:
    return BUILDERS[topic.slug](request)


def plain_text(topic: Topic, request=None) -> str:
    """Everything a topic page says, as one string (search)."""
    parts = [topic.title, term_text(topic.summary)]
    for s in sections(topic, request):
        parts += [s.heading, *s.paras, *s.items]
    extra = current_text(topic.slug)
    if extra:
        parts.append(extra.body)
    return "\n".join(parts)


# --- The board's own words ----------------------------------------------------------------


def current_text(slug: str):
    from community.models import HelpText

    return HelpText.objects.filter(topic=slug).order_by("-saved_at", "-id").first()


def text_history(slug: str, limit: int = 10) -> list:
    from community.models import HelpText

    return list(
        HelpText.objects.filter(topic=slug)
        .select_related("saved_by")
        .order_by("-saved_at", "-id")[:limit]
    )


def save_text(slug: str, body: str, *, actor, request=None):
    """A new version of the board's text on a help page (append-only)."""
    from audit.services import record_event
    from community.models import HelpText

    policy.require(actor, "help.edit")
    if slug not in BY_SLUG:
        raise HelpError("Unknown help page.")
    body = (body or "").replace("\r\n", "\n").strip()
    if len(body) > MAX_TEXT:
        raise HelpError(f"Please keep it under {MAX_TEXT:,} characters.")
    current = current_text(slug)
    if current is not None and current.body == body:
        raise HelpError("Nothing changed.")
    if current is None and not body:
        raise HelpError("Write something to add to the page.")
    with transaction.atomic():
        row = HelpText.objects.create(
            topic=slug, body=body, saved_by=None if actor is policy.SYSTEM else actor
        )
        record_event(
            "help.text_saved",
            actor=None if actor is policy.SYSTEM else actor,
            request=request,
            target=row,
            metadata={"topic": slug, "cleared": not body},
        )
    return row


_BOLD = re.compile(r"\*\*(.+?)\*\*")
_LINK = re.compile(r"\[([^\]\n]{1,200})\]\(((?:https://|/)[^\s()<>\"']{0,500})\)")


def _inline(line: str) -> str:
    """One escaped line with **bold** and [links](https://... or /path)."""
    out, pos = [], 0
    for m in _LINK.finditer(line):
        out.append(_bold(escape(line[pos : m.start()])))
        href = m.group(2)
        if not _safe_href(href):
            out.append(_bold(escape(m.group(0))))
        else:
            rel = ' rel="noopener noreferrer"' if href.startswith("https://") else ""
            out.append(f'<a href="{escape(href)}"{rel}>{_bold(escape(m.group(1)))}</a>')
        pos = m.end()
    out.append(_bold(escape(line[pos:])))
    return "".join(out)


def _safe_href(href: str) -> bool:
    """A link the help text may carry (EXP-005): an https:// address with a
    host, or a path on this site. Never scheme-relative (``//host``), never
    a backslash (browsers read ``/\\host`` as ``//host``), never whitespace,
    control or invisible formatting characters."""
    if not href or "\\" in href:
        return False
    if any(ch.isspace() or unicodedata.category(ch) in ("Cc", "Cf") for ch in href):
        return False
    if href.startswith("https://"):
        try:
            parts = urlsplit(href)
            host = parts.hostname
        except ValueError:  # e.g. "https://[bad" (CodeRabbit sweep): no link
            return False
        return parts.scheme == "https" and bool(host)
    if href.startswith("/") and not href.startswith("//"):
        return url_has_allowed_host_and_scheme(href, allowed_hosts=None)
    return False


def _bold(escaped: str) -> str:
    return _BOLD.sub(lambda m: f"<strong>{m.group(1)}</strong>", escaped)


def render_text(body: str) -> str:
    """The board's text as safe HTML: every character escaped, then
    paragraphs, "- " lists, "## " headings, **bold** and links."""
    html: list[str] = []
    items: list[str] = []
    para: list[str] = []

    def flush():
        if para:
            html.append("<p>" + "<br>".join(_inline(p) for p in para) + "</p>")
            para.clear()
        if items:
            html.append("<ul>" + "".join(f"<li>{_inline(i)}</li>" for i in items) + "</ul>")
            items.clear()

    for raw in (body or "").splitlines():
        line = raw.strip()
        if not line:
            flush()
        elif line.startswith(("- ", "* ")):
            if para:
                flush()
            items.append(line[2:].strip())
        elif line.startswith("#"):
            flush()
            html.append(f"<h3>{_inline(line.lstrip('#').strip())}</h3>")
        else:
            if items:
                flush()
            para.append(line)
    flush()
    return mark_safe("".join(html))  # noqa: S308  # nosec B308 B703: built only from escaped text


# --- After the sign-up steps ---------------------------------------------------------------


def after_setup_url(user, request=None) -> str:
    """Where the guided first sign-in ends: Getting started one step per
    screen once (owner, 2026-11-30) for someone with a checklist, the welcome
    page once for anyone else who may see help, else the dashboard. Never a
    blocking step: every screen is an ordinary signed-in page with links.
    A step opened from the flow (the notices choice) goes back to it."""
    import datetime

    from django.utils import timezone

    from community import checklist

    back = checklist.flow_return(request)
    if back:
        return back

    joined = getattr(user, "date_joined", None)
    # Only for a login made recently (the checklist's window, at least 30
    # days): an owner who signed up long before D73 is not sent there.
    recent = joined and timezone.now() - joined <= datetime.timedelta(
        days=max(checklist.window_days(), 30)
    )
    if (
        recent
        and enabled(request)
        and policy.can(user, "help.view")
        and not checklist.welcome_seen(user)
    ):
        if checklist.for_user(user, request) is not None:
            return reverse("getting_started_flow")
        return reverse("welcome")
    return reverse("home")
