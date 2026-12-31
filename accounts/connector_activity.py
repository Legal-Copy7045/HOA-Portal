"""The Claude connector's reads of the two logs that hold people's details (D-CONNECTOR, owner
2026-12-30: "a lot of my questions are going to be 'why'"): Sends and deliveries, and the
Activity log. Each the same as its page and its permission, read only.

Every row first goes through what the page itself hides from this viewer (a matter they are
recused from, an item they can't open, a private agenda item). Then names, home addresses and
email addresses are left out (D-CONNECTOR-NAMES): a home is its lot number, and only a board
member's use of board powers keeps the name. Who voted, was nominated, answered a survey
or wrote a vendor review is never told.
"""

from __future__ import annotations

import datetime
import re

from django.apps import apps
from django.utils import timezone

from accounts import connector_names as names
from accounts.connector_logs import MAX_DAYS, _about, _next, clean_log
from accounts.connector_reads import _bool, _clean, _ct, _hide_contacts, _page, _whole

MAX_DETAIL = 300  # characters of one detail of an activity row
MAX_RECIPIENTS = 20

# What an owner answered stays theirs: these rows tell nobody, no record and no detail. An action
# that records a person's choice belongs here (accounts/tests/test_connector_activity.py checks).
SECRET_ACTIONS = frozenset(
    (
        "vote.ballot_cast",
        "vote.co_owners_told",
        "vote.link_refused",
        "election.ballot_cast",
        "election.nominated",
        "election.candidate_accepted",
        "election.candidate_declined",
        "election.candidate_withdrawn",
        "election.session_requested",
        "amendment.ballot_cast",
        "amendment.copy_made",
        "amendment.copy_failed",
        "amendment.paper_received",
        "amendment.paper_unmatched",
        "amendment.paper_checked",
        "amendment.paper_check_refused",
        "survey.responded",
        "vendor_review.submitted",
        "vendor_review.withdrawn",
        "vendor_review.reported",
        "vendor_review.photo_added",
        "vendor_review.photo_removed",
        "meeting.proxy_granted",
        "meeting.proxy_revoked",
    )
)
# A sysadmin's every request is a row with the name of its page: the pages an owner votes, stands
# for the board or answers a survey on are secret too.
_ANSWER_PAGES = re.compile(
    r"^(?:amendment_(?:ballot$|cast|copy|photo|paper_mailed)|ballot_link|votes?$|voting$"
    r"|vote_(?:detail|action)$|elections?$|election_(?:detail|action)$|nomination_decide|proxy_"
    r"|surveys?$|survey_(?:detail|action)$|vendor_review_(?:mine|write|edit|photo|report|action)$"
    r"|vendor_review_photo_(?:add|remove)$)"
)
# Board areas' actions that an owner takes: the login is their home's, not the board's.
AS_AN_OWNER = frozenset(("agenda.topic_requested",))
# A file added to one of these tells who wrote the review.
SECRET_FILES = frozenset(("community.reviewphoto",))
PRIVATE = "someone (answers stay private)"
SECRET_MAIL = frozenset(("vote_cast", "vote_reminder"))
# Mail only those get who voted, haven't yet, were nominated or wrote a review, by the portal's
# own subjects (governance.elections, .services, .window, .amendment_copies; vendor_reviews).
_ANSWERED = re.compile(
    r"your ballot as recorded|your home has voted|\bvote by \w|your board nomination"
    r"|you've been nominated for|(?:accepted|declined) your nomination"
    r"|withdrew from the election|nominations now close"
    r"|\byour review of .+ was |a photo on your review",
    re.I,
)
# Work only the board or its sysadmins do: a board member is named for it, as in the minutes.
BOARD_AREAS = frozenset(
    (
        "access_review",
        "accounting",
        "agenda",
        "amendment",
        "analytics",
        "announcement",
        "anomaly",
        "approval_rules",
        "backup",
        "bank_feed",
        "base_calendar",
        "board",
        "board_letter",
        "books",
        "branding",
        "budget",
        "bulk",
        "capital",
        "capital_contribution",
        "cashflow",
        "category",
        "chart",
        "collections",
        "community",
        "community_guide",
        "compliance",
        "config",
        "connector",
        "consent",
        "contract",
        "core",
        "decisions",
        "delayed",
        "demo",
        "disbursement",
        "election",
        "expense_line",
        "faq",
        "feature",
        "finance",
        "help",
        "historic",
        "incident",
        "insights",
        "inspection",
        "insurance",
        "interfund",
        "investments",
        "invoice",
        "legal",
        "letter",
        "lot_map",
        "mailing",
        "office",
        "owner_comm",
        "payables",
        "petty_cash",
        "privacy",
        "records",
        "register",
        "renewals",
        "reserve_due",
        "reserves",
        "resolution",
        "retention",
        "role",
        "rules",
        "seat",
        "security",
        "service",
        "setup",
        "setup_mode",
        "signers",
        "sole_board",
        "special_assessment",
        "standing",
        "survey",
        "system",
        "tax",
        "testcopy",
        "testers",
        "vendor",
        "vendor_check",
        "vendor_review",
        "vote",
        "welcome",
        "writeoff",
        "year_end",
    )
)
# Details that name a person or a login by number under a name of their own.
_POINTS_AT = {
    "voter_id": "login",
    "duplicate_id": "person",
    "keeper_id": "person",
    "kept_by": "person",
    "buyer_ids": "person",
    "existing_ids": "person",
    "assignee_id": "login",
    "subject_id": "login",
    "printed_by": "login",
    "demo_switch_by": "login",
}
# Claude's own look-ups would fill the list: only when asked for.
OWN_CALLS = "connector.call"
_REFERENCE = re.compile(r"^<?([\w.+/=-]{4,120})(?:@[\w.-]+)?>?$")


def _window(arguments: dict) -> tuple[datetime.date, datetime.date]:
    today, to = timezone.localdate(), arguments.get("to")
    end = today
    if to is not None:
        try:
            end = min(datetime.date.fromisoformat(to), today)
        except (TypeError, ValueError):
            raise _ct().ToolError("to must be a day, such as 2026-12-30.") from None
    days = _whole(arguments, "days", 1, MAX_DAYS) or 7
    # The first years of the calendar have no day before them.
    return max(end, datetime.date(2000, 1, 1)) - datetime.timedelta(days=days - 1), end


def _finish(out: dict, first, last, start: int, shown: int, total: int) -> dict:
    out["from"], out["to"] = first.isoformat(), last.isoformat()
    out["page"] += f"?from={first.isoformat()}&to={last.isoformat()}"
    return _next(out, start, shown, total)


# --- Sends and deliveries -----------------------------------------------------------------------


def _who_got_it(name: str) -> str:
    """A recipient as a home or a role; a name the register doesn't know is not shown."""
    if not name:
        return "someone not in People"
    label = names.mask(_hide_contacts(name))
    return names.Shown(label if label != name else names.SOMEONE)


def _is_answer(row) -> bool:
    """Mail that tells by itself what its reader or its sender did: neither home is given. The
    sender is the person whose own ballot sent it."""
    return row.about_key.partition(":")[0] in SECRET_MAIL or bool(_ANSWERED.search(row.subject))


def _recipients(row) -> list[str]:
    if _is_answer(row):
        return [names.Shown(names.AN_OWNER)]
    if row.recipients:
        found = [_who_got_it(p["name"]) for p in row.recipients]
    elif row.channel == "mail" or re.fullmatch(r"\d+ recipients|One recipient|", row.to):
        found = [names.Shown(names.mask(row.to))] if row.to else []
    else:
        found = [_who_got_it(row.to)]
    return list(dict.fromkeys(found))


def _reference(text: str) -> str:
    """The service's own reference, to find the message there: never a mail address's domain."""
    match = _REFERENCE.match(text or "")
    return names.Shown(match[1]) if match else ""


def _subject(row) -> str:
    text = _clean(row.subject)
    # "Lot 7 accepted your nomination" says it in the subject itself.
    return names.Shown(re.sub(r"\bLot \d+\b", names.AN_OWNER, text)) if _is_answer(row) else text


def _has(text: str, words: list[str]) -> bool:
    """Every word is in it; a number only whole, and after "lot" only as that home."""
    wanted = re.sub(r"\blot #?(\d+)\b", r"lot\\ \1", " ".join(words))
    for word in re.split(r"(?<!\\) ", wanted):
        plain = word.replace("\\ ", " ")
        start = r"(?<!\d)" if plain[0].isdigit() else r"\b" if " " in plain else ""
        end = r"(?!\d)" if plain[-1].isdigit() else ""
        if not re.search(start + re.escape(plain) + end, text):
            return False
    return True


def messages_sent(user, arguments: dict) -> dict:
    """Every email and letter handed to a mail service, newest first, with what the service
    reported back. The text of an email is never kept."""
    from comms import sends

    ct = _ct()
    words, start = _about(arguments), _whole(arguments, "start", 0, 100_000) or 0
    problems = _bool(arguments, "problems_only", False)
    first, last = _window(arguments)
    found = []
    # Withheld before anything is looked for, as on the page.
    for row in sends.withhold(user, sends.all_sends(first, last)):
        if problems and not row.flagged:
            continue
        to = _recipients(row)
        shown = {
            "sent": ct._when(row.at),
            "by": "email" if row.channel == "email" else "letter",
            "what": names.Shown(row.what),
            "about": names.Shown(row.about),
            "subject": _subject(row),
            "to": to[:MAX_RECIPIENTS],
            "sent_by": names.Shown(PRIVATE) if _is_answer(row) else _clean(row.by),
            "status": clean_log(row.label),
            "reported": ct._when(row.reported_at),
            "needs_a_look": row.flagged,
            "service": names.Shown(row.service),
            "reference": _reference(row.reference),
        }
        if len(to) > MAX_RECIPIENTS:
            shown["to_more"] = len(to) - MAX_RECIPIENTS
        if not row.subject and row.no_subject:
            shown["no_subject_because"] = names.Shown(row.no_subject)
        if words:
            # Only in what the answer shows, so a search never tells whose home a name is.
            text = " ".join(
                [*(str(shown[k]) for k in ("what", "about", "subject", "status")), *to]
            ).casefold()
            if not _has(text, words):
                continue
        found.append(shown)
    rows = found[start : start + ct.MAX_ROWS]
    out = _page(
        rows,
        len(found),
        "sends",
        need_a_look=sum(1 for r in found if r["needs_a_look"]),
    )
    return _finish(out, first, last, start, len(rows), len(found))


# --- The activity log ---------------------------------------------------------------------------


def _ids(events) -> tuple[set[int], set[int], set[int]]:
    """The lots, people and logins these rows name by number."""
    lots, people, logins = set(), set(), set()
    kinds = {"community.lot": lots, "community.person": people, "accounts.user": logins}
    for e in events:
        if str(e.target_id).isdigit() and (e.target_type or "").lower() in kinds:
            kinds[e.target_type.lower()].add(int(e.target_id))
        for key, value in (e.metadata or {}).items():
            where = _kind(key)
            into = {"lot": lots, "person": people, "login": logins}.get(where)
            if into is not None:
                into.update(_numbers(value))
    return lots, people, logins


def _kind(key: str) -> str:
    """What a detail's number points at: a home, a person, a login or "" for anything else."""
    if key in _POINTS_AT:
        return _POINTS_AT[key]
    base = re.sub(r"_ids?$", "", key)
    if base == key:
        return ""
    if base == "lot" or base.endswith("_lot"):
        return "lot"
    if base == "person" or base.endswith("_person"):
        return "person"
    return "login" if base == "user" or base.endswith("_user") else ""


def _numbers(value) -> list[int]:
    """The audit log keeps several numbers as one text: "12,13"."""
    if isinstance(value, bool):
        return []
    values = value if isinstance(value, (list, tuple)) else str(value).split(",")
    return [int(v) for v in values if re.fullmatch(r" ?\d{1,9}", str(v), re.ASCII)]


class _Known:
    """The homes, people and logins of one answer, read once."""

    def __init__(self, user, events) -> None:
        from django.contrib.auth import get_user_model

        from community.models import Lot, Person

        lots, people, logins = _ids(events)
        self.lots = {x.pk: names.home(x) for x in Lot.objects.for_user(user).filter(pk__in=lots)}
        self.people = {
            p.pk: p.display_name for p in Person.objects.for_user(user).filter(pk__in=people)
        }
        self.logins = {
            u.pk: u for u in get_user_model().objects.select_related("person").filter(pk__in=logins)
        }

    def one(self, kind: str, pk: int, in_role: bool) -> str:
        from core.people import display_name

        if kind == "lot":
            return self.lots.get(pk) or names.Shown("a home")
        if kind == "person":
            return _person(self.people.get(pk, ""), in_role)
        return _person(display_name(self.logins[pk]) if pk in self.logins else "", in_role)


def _person(name: str, in_role: bool) -> str:
    label = names.mask(name) if name else names.SOMEONE
    if label == names.A_BOARD_MEMBER and in_role:
        return names.role_name(name)
    if label == name:  # not in the register, such as a manager's login: a role is enough
        label = names.SOMEONE
    return names.Shown(label)


def _is_secret(event) -> bool:
    """Whether the row tells what a person answered (``SECRET_ACTIONS``), or which page of
    theirs a sysadmin who is an owner used to do it."""
    if event.action == "sysadmin.request":
        return bool(_ANSWER_PAGES.search(str((event.metadata or {}).get("view", ""))))
    if event.action.startswith("attachment."):  # only the writer adds a review's photo
        return (event.target_type or "").lower() in SECRET_FILES
    return event.action in SECRET_ACTIONS


def _who(event, user, in_role: bool) -> str:
    from core.people import display_name

    if event.actor_id:
        if event.actor_id == user.pk:
            return "you"
        return _person(display_name(event.actor), in_role)
    if event.channel == "worker":
        return "the portal (background task)"
    if event.channel == "cli":
        return "a server command"
    return "the portal" if event.actor_type == "system" else "nobody signed in"


def _record(event, known: _Known, in_role: bool) -> str:
    kind, pk = (event.target_type or ""), str(event.target_id or "")
    if not kind:
        return ""
    whose = {"community.lot": "lot", "community.person": "person", "accounts.user": "login"}
    if kind.lower() in whose:
        return known.one(whose[kind.lower()], int(pk), in_role) if pk.isdigit() else ""
    try:
        label = str(apps.get_model(kind)._meta.verbose_name)
    except (LookupError, ValueError):
        return clean_log(kind)
    return names.Shown(f"{label} #{pk}") if pk.isdigit() else names.Shown(label)


def _details(event, known: _Known, in_role: bool) -> dict:
    """The row's details: numbers of homes and people as the home or the role, texts cleaned."""
    out = {}
    # Never a board member's name beside a home: it would tell where they live.
    kinds = {_kind(str(key)) for key in event.metadata or {}}
    in_role = in_role and "lot" not in kinds and event.target_type != "community.lot"
    for key, value in (event.metadata or {}).items():
        key = str(key)
        if key.endswith("_hash") or value in (None, "", [], {}):
            continue
        kind = _kind(key)
        if kind:
            found = _numbers(value)
            if not found:
                continue
            shown = [known.one(kind, n, in_role) for n in found[:MAX_RECIPIENTS]]
            name = re.sub(r"_ids?$", "", key).replace("lot", "home")
            more = len(found) - MAX_RECIPIENTS
            text = ", ".join(dict.fromkeys(shown)) + (f" and {more} more" if more > 0 else "")
            out[name] = names.Shown(text)
        elif isinstance(value, (bool, int, float)):
            out[key] = value
        else:
            out[key] = clean_log(str(value), MAX_DETAIL)
    return out


def activity(user, arguments: dict) -> dict:
    """The activity log: who did what and when, the portal's own work and every sign-in too,
    newest first, with each row's outcome and details."""
    from audit import views as log
    from audit.models import AuditEvent, Outcome

    ct = _ct()
    words, start = _about(arguments), _whole(arguments, "start", 0, 100_000) or 0
    failed_only = _bool(arguments, "failed_only", False)
    first, last = _window(arguments)
    events = AuditEvent.objects.filter(
        occurred_at__gte=log._bounds(first),
        occurred_at__lt=log._bounds(last + datetime.timedelta(days=1)),
    )
    if failed_only:
        events = events.exclude(outcome=Outcome.SUCCESS)
    # Looked for in the action's own words only: they stay on a withheld row too.
    if words:
        fits = []
        for action in events.order_by().values_list("action", flat=True).distinct():
            text = f"{action} {log.area_label(log.area_of(action))}".casefold()
            if all(w in text or w.replace(" ", "_") in text for w in words):
                fits.append(action)
        events = events.filter(action__in=fits)
    calls_left_out = 0
    if not any(w.startswith("connector") for w in words):
        calls_left_out = events.filter(action=OWN_CALLS).count()
        events = events.exclude(action=OWN_CALLS)
    total = events.count()
    found = list(
        events.select_related("actor__person").order_by("-occurred_at", "-id")[
            start : start + ct.MAX_ROWS
        ]
    )
    log._withhold(user, found)
    known = _Known(user, found)
    rows = []
    for e in found:
        area = log.area_of(e.action)
        row = {
            "at": ct._when(e.occurred_at),
            "area": names.Shown(log.area_label(area)),
            "action": names.Shown(e.action),
            "outcome": names.Shown(e.get_outcome_display()),
        }
        if getattr(e, "withheld", False):
            row["withheld"] = names.Shown(log.RECUSED_WORDS)
        elif _is_secret(e):
            row["who"] = names.Shown(PRIVATE)
        else:
            in_role = area in BOARD_AREAS and e.action not in AS_AN_OWNER
            row |= {
                "who": names.Shown(_who(e, user, in_role)),
                "record": _record(e, known, in_role),
                "details": _details(e, known, in_role),
            }
        rows.append(row)
    out = _page(rows, total, "activity_log")
    if calls_left_out:
        out["claude_lookups_left_out"] = calls_left_out
    return _finish(out, first, last, start, len(rows), total)
