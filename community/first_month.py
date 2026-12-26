"""The first month in a board office or as an ARC reviewer (issue 697): one short list for each
office the person holds, above the general steps on Getting started. A new treasurer used to get
an owner's steps and nothing about the books.

Each step links to the page where the work is done and is ticked off by the person (a HelpMark
of their own login, as the other steps are). A step whose page the person can't open is left out,
so narrowing an office on Board permissions never leaves a dead link. A list goes when all its
steps are done. The dashboard says so in one line while the office is new.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from django.urls import reverse
from django.utils import timezone

from community import checklist
from community.models import Office
from core import features, policy
from core.scoping import system_access

BOARD, ARC = "board", "arc"
DASHBOARD_DAYS = 45  # the dashboard's line, counted from the day the office began
HIDDEN = "first_month"  # the DISMISSED mark, with the day the office began: a later one shows


@dataclass(frozen=True)
class Task:
    key: str
    title: str
    detail: str
    page: str  # URL name, with an optional ?query
    permission: tuple[str, ...]
    label: str


LISTS: dict[str, tuple[str, tuple[Task, ...]]] = {
    Office.PRESIDENT: (
        "Your first month as president",
        (
            Task(
                "decide",
                "Decide what is waiting for you",
                "Approvals and votes from the board. Your vote counts the same as every other "
                "member's.",
                "decisions",
                ("agenda.decide",),
                "Decisions waiting for you",
            ),
            Task(
                "agenda",
                "See what the board has to decide next",
                "Put items to a vote here, by written consent or at a meeting.",
                "board_agenda",
                ("agenda.view",),
                "Board agenda",
            ),
            Task(
                "meetings",
                "Find the next board meeting",
                "Its page holds the notice, the packet and, on the day, the live meeting you run.",
                "calendar?manage=1",
                ("meeting.manage",),
                "Calendar",
            ),
            Task(
                "access",
                "Check who can sign in",
                "Look for anyone who has left the board, and record that you checked. Do it again "
                "every quarter.",
                "access_review",
                ("access_review.record",),
                "Access review",
            ),
            Task(
                "rules",
                "Read what needs a second person",
                "How many board members approve a bill, a notice or a contract.",
                "approval_rules",
                ("approval_rules.view",),
                "Approval rules",
            ),
            Task(
                "money",
                "Read the money page with the treasurer",
                "What is in the bank, what is owed and what needs a decision.",
                "finance_overview",
                ("finance.view",),
                "Finance overview",
            ),
        ),
    ),
    Office.TREASURER: (
        "Your first month as treasurer",
        (
            Task(
                "signers",
                "Get on the bank's signature card",
                "You pay bills at the bank; the portal records them. Keep at least two signers.",
                "bank_signers",
                ("signers.view",),
                "Bank signers",
            ),
            Task(
                "bills",
                "Look through the bills",
                "Enter new ones and record the payments you made. Another board member approves "
                "each bill you enter.",
                "invoices",
                ("finance.view",),
                "Invoices",
            ),
            Task(
                "close",
                "Match the bank lines and close last month",
                "The page lists what is left to do before the month can close.",
                "books_close",
                ("books.view",),
                "Month and year close",
            ),
            Task(
                "behind",
                "See which homes are behind",
                "And whether each has had its reminder.",
                "collections",
                ("finance.view",),
                "Collections",
            ),
            Task(
                "budget",
                "Read this year's budget",
                "Next year's is drafted in September.",
                "budgets",
                ("finance.view",),
                "Budgets",
            ),
            Task(
                "duties",
                "See what falls due in the year",
                "Tax return, 1099s, the yearly accounting to owners and the move to the reserve.",
                "tasks?tab=deadlines",
                ("task.manage",),
                "Tasks and deadlines",
            ),
        ),
    ),
    Office.SECRETARY: (
        "Your first month as secretary",
        (
            Task(
                "inbox",
                "Answer the owners who are waiting",
                "Reply, or assign the question to someone. Your name isn't shown to the owner "
                "unless you choose it.",
                "inbox",
                ("request.manage",),
                "Inbox",
            ),
            Task(
                "records",
                "Check the requests to see records",
                "Each one has a due date.",
                "records_requests",
                ("records_request.manage",),
                "Records requests",
            ),
            Task(
                "meetings",
                "Open the next meeting",
                "Draft its notice in good time, build the packet, and finish the minutes "
                "afterward, all from its page.",
                "calendar?manage=1",
                ("meeting.manage",),
                "Calendar",
            ),
            Task(
                "mail",
                "Send the letters that are waiting",
                "Owners without email get theirs on paper.",
                "paper_mail",
                ("mail.print",),
                "Paper mail",
            ),
            Task(
                "due",
                "See what is due",
                "Notices, filings and renewals, with their dates.",
                "tasks",
                ("task.manage",),
                "Tasks and deadlines",
            ),
        ),
    ),
    BOARD: (
        "Your first month on the board",
        (
            Task(
                "agenda",
                "See what the board is working on",
                "Items waiting for a vote or a meeting. Add your own here.",
                "board_agenda",
                ("agenda.view",),
                "Board agenda",
            ),
            Task(
                "meetings",
                "Find the next board meeting",
                "Its packet and agenda are on its page, and on the day you join and vote there.",
                "calendar?manage=1",
                ("meeting.manage",),
                "Calendar",
            ),
            Task(
                "rules",
                "Read what needs a second person",
                "How many board members approve a bill, a notice or a contract.",
                "approval_rules",
                ("approval_rules.view",),
                "Approval rules",
            ),
            Task(
                "money",
                "Read the money page",
                "What is in the bank, what is owed and what needs a decision.",
                "finance_overview",
                ("finance.view",),
                "Finance overview",
            ),
        ),
    ),
    ARC: (
        "Your first month as an ARC reviewer",
        (
            Task(
                "queue",
                "Look for requests that need you",
                "Vote on each one, with your reasons for the owner. The request's page says how "
                "many must agree. Your own home and your neighbors' are left out.",
                "arc_list",
                ("arc.view_all",),
                "ARC review queue",
            ),
            Task(
                "documents",
                "Read what the Declaration says about home changes",
                "A denial names the section or rule it is based on.",
                "documents",
                ("document.view_owner",),
                "Documents",
            ),
            Task(
                "guide",
                "Read the guide for reviewers",
                "A request's page, your vote, conditions and the neighbors' answers, with "
                "pictures.",
                "guide:arc",
                ("guide.arc",),
                "Guide for ARC reviewers",
            ),
        ),
    ),
}

MARKS = frozenset(f"fm_{who}_{t.key}" for who, (_title, tasks) in LISTS.items() for t in tasks)


@dataclass
class FirstMonth:
    who: str
    title: str
    steps: list = field(default_factory=list)

    @property
    def done(self) -> int:
        return sum(1 for s in self.steps if s.done)

    @property
    def total(self) -> int:
        return len(self.steps)

    @property
    def left(self) -> int:
        return self.total - self.done


def offices(user) -> list[str]:
    """Which lists this person gets: one for each office they hold, the board member's own only
    without an office, and the reviewer's."""
    roles = policy.roles_for(user)
    out = []
    if policy.BOARD in roles.groups:
        out = [
            o for o in (Office.PRESIDENT, Office.TREASURER, Office.SECRETARY) if o in roles.offices
        ]
        out = out or [BOARD]
    if policy.ARC_REVIEWER in roles.groups:
        out.append(ARC)
    return [str(o) for o in out]


def _url(page: str) -> str:
    name, _, query = page.partition("?")
    name, _, arg = name.partition(":")
    return reverse(name, args=[arg] if arg else []) + (f"?{query}" if query else "")


def _open(task: Task, user, request) -> bool:
    name = task.page.partition("?")[0].partition(":")[0]
    return features.url_name_enabled(name, request) and any(
        policy.can(user, p) for p in task.permission
    )


def lists(user, request=None) -> list[FirstMonth]:
    """The lists with something left to do."""
    from community.models import HelpMark

    if not checklist.enabled_for(user, request):
        return []
    marks = checklist._marks(user)
    out = []
    for who in offices(user):
        title, tasks = LISTS[who]
        steps = [
            checklist.Step(
                f"fm_{who}_{t.key}",
                t.title,
                t.detail,
                _url(t.page),
                (HelpMark.Kind.OPENED, f"fm_{who}_{t.key}") in marks,
                t.label,
                action=f"seen_fm_{who}_{t.key}",
                action_label="Done",
            )
            for t in tasks
            if _open(t, user, request)
        ]
        found = FirstMonth(who, title, steps)
        if found.left:
            out.append(found)
    return out


def _something_new(user) -> bool:
    """Whether a seat, office or ARC reviewer role of theirs began lately that they did not
    hold until then: another term, or the same office again, is no first month."""
    from community.models import BoardSeat, OfficeHolding, Role, RoleAssignment

    person_id = policy.roles_for(user).person_id
    today, day = timezone.localdate(), datetime.timedelta(days=1)
    with system_access("first month: what they held until now"):
        held = [
            *(
                ("seat", *row)
                for row in BoardSeat.objects.filter(person_id=person_id).values_list(
                    "term_start", "ended_on"
                )
            ),
            *(
                ("arc", *row)
                for row in RoleAssignment.objects.filter(
                    person_id=person_id, role=Role.ARC_REVIEWER
                ).values_list("start_date", "end_date")
            ),
            *OfficeHolding.objects.filter(person_id=person_id).values_list(
                "office", "start_date", "end_date"
            ),
        ]
    return any(
        start <= today
        and today - start <= DASHBOARD_DAYS * day
        and (end is None or end > today)
        and not any(
            other == what and before < start and until is not None and until >= start - day
            for other, before, until in held
        )
        for what, start, end in held
    )


def dashboard_line(user, request=None) -> dict | None:
    """One line on the dashboard while the office is new: its title, how far along, the page."""
    from community.models import HelpMark

    if not offices(user) or not checklist.enabled_for(user, request):
        return None
    began = policy.roles_for(user).volunteer_since
    if (HelpMark.Kind.DISMISSED, f"{HIDDEN}:{began}") in checklist._marks(user):
        return None
    if began is None or timezone.localdate() - began > datetime.timedelta(days=DASHBOARD_DAYS):
        return None
    found = lists(user, request)
    if not found or not _something_new(user):
        return None
    return {
        "title": found[0].title if len(found) == 1 else "Your first month in your new roles",
        "done": sum(f.done for f in found),
        "total": sum(f.total for f in found),
        "url": reverse("getting_started") + "#first-month",
    }
