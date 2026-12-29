"""The one Votes and surveys page: formal votes, board elections and surveys in a single
list with filters (open or past, and type), the board's "New ..." forms, and
"Give a proxy" for coming owners' meetings.

The old list pages (``votes``, ``elections``, ``surveys``) redirect here with
their type preselected; they still take the create forms' POSTs, and a
refused form comes back on this page with what was typed. Each kind keeps its
own records and rules (formal votes are binding, surveys are not; election
ballots stay unlinkable); only the list is shared.
"""

from __future__ import annotations

import datetime

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from core import features, nav_labels, policy
from core.dates import short_date
from governance import elections as election_services
from governance import services, surveys, window
from governance.models import (
    Election,
    ElectionState,
    Meeting,
    MeetingKind,
    MeetingStatus,
    Proxy,
    Vote,
    VoteKind,
    VoteStatus,
)
from governance.stages import voter_or_staff

TYPES = ("votes", "elections", "surveys")
_OWNER_MEETINGS = (MeetingKind.ANNUAL, MeetingKind.SPECIAL)


def _coming_owner_meetings(user):
    return Meeting.objects.for_user(user).filter(
        kind__in=_OWNER_MEETINGS, status=MeetingStatus.SCHEDULED, starts_at__gte=timezone.now()
    )


class _MeetingChoice(forms.ModelChoiceField):
    def label_from_instance(self, m):
        return f"{m.title} · {timezone.localtime(m.starts_at):%b %-d, %Y}"


_LOCAL = "%Y-%m-%dT%H:%M"


def _when_widget():
    return forms.DateTimeInput(attrs={"type": "datetime-local"}, format=_LOCAL)


class WindowForm(forms.Form):
    """The voting window (D61): both times are required; the service checks
    the order and the shortest voting period (rule vote.min_open_days)."""

    opens_at = forms.DateTimeField(
        label="Voting opens",
        widget=_when_widget(),
        help_text="Now or later. Ballots are taken from this time.",
    )
    closes_at = forms.DateTimeField(
        label="Voting closes",
        widget=_when_widget(),
        help_text="Voting closes by itself at this time.",
    )

    def __init__(self, *args, **kwargs):
        from governance import window

        kwargs.setdefault("auto_id", "window_%s")
        super().__init__(*args, **kwargs)
        days = window.min_open_days()
        self.fields["closes_at"].help_text = (
            f"At least {days} day{'s' if days != 1 else ''} after it opens. "
            "Voting closes by itself at this time."
        )

    def clean(self):
        data = super().clean()
        opens_at, closes_at = data.get("opens_at"), data.get("closes_at")
        if opens_at and closes_at and closes_at <= opens_at:
            self.add_error("closes_at", "Voting must close after it opens.")
        return data

    @classmethod
    def initial_for(cls, opens_at=None, closes_at=None):
        from governance import window

        now = timezone.localtime().replace(second=0, microsecond=0)
        opens_at = opens_at or now
        closes_at = closes_at or (
            max(opens_at, now) + datetime.timedelta(days=window.min_open_days() + 1)
        )
        return {
            "opens_at": timezone.localtime(opens_at).strftime(_LOCAL),
            "closes_at": timezone.localtime(closes_at).strftime(_LOCAL),
        }


class NominationsCloseForm(forms.Form):
    """Move the nominations closing time later (0.60.0)."""

    nominations_close_at = forms.DateTimeField(
        label="Nominations now close on",
        widget=_when_widget(),
        help_text="Later than now set. Nominees are emailed the new time.",
    )

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("auto_id", "nominations_%s")
        super().__init__(*args, **kwargs)


class ExtendForm(forms.Form):
    closes_at = forms.DateTimeField(
        label="New closing time",
        widget=_when_widget(),
        help_text="Later than the current deadline. A deadline can be extended once.",
    )
    reason = forms.CharField(
        label="Why", max_length=300, help_text="Shown to owners in the update email."
    )

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("auto_id", "extend_%s")
        super().__init__(*args, **kwargs)


def _type_label(key: str, label: str) -> str:
    """The type with the share it needs now, e.g. "Amend the Declaration (75% of
    all homes that can vote)"."""
    from governance import vote_types

    percent, basis, _cite = vote_types.threshold(key)
    if percent is None:
        return label
    return f"{label} ({percent}% of {vote_types.BASES[basis]})"


class VoteForm(forms.Form):
    """Formal (binding) votes only. Informal polls are surveys now."""

    title = forms.CharField(max_length=200)
    description = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 3}))
    options = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="One option per line, e.g. Yes / No / Abstain.",
    )
    secret = forms.BooleanField(
        label="Secret ballot", required=False, help_text="Counts only: nobody sees who chose what."
    )
    opens_at = forms.DateTimeField(
        label="Voting opens",
        widget=_when_widget(),
        help_text="Now or later. You open the vote from its page; ballots count from then.",
    )
    closes_at = forms.DateTimeField(
        label="Voting closes",
        widget=_when_widget(),
        help_text="Voting closes by itself at this time.",
    )
    meeting = _MeetingChoice(
        label="At meeting",
        queryset=Meeting.objects.none(),
        required=False,
        empty_label="(none)",
        help_text="The coming owners' meeting this vote belongs to, if any.",
    )
    # 0.103 review BUG-005 (owner 2026-12-12): no type is preselected; General
    # is chosen on purpose, and refused when the wording names a typed matter
    # (0.105.0 EXP-004: as is any other type than the one the wording names).
    vote_type = forms.ChoiceField(
        label="Type of vote",
        choices=(),
        error_messages={"required": "Choose the type of vote."},
        help_text=(
            "Picks the share needed to pass, set per type in Community settings (Voting "
            "thresholds): of the ballots cast, or of all homes that can vote. A vote about "
            "amending the Declaration or Bylaws, ending the community, removing a director, "
            "rejecting the budget or a capital improvement is filed under that type, never "
            "General or another type. Amending the Declaration or Bylaws and removing a director "
            "are voted only at an owners' meeting: choose it above, and give its notice first. "
            "Amend the Bylaws follows 68 Pa.C.S. § 5306(a)(6)(ii): "
            "taken only at the meeting chosen above, noticed at least 14 days ahead; online "
            "ballots are absentee ballots and close when the meeting starts; the board names "
            "an independent reviewer before voting opens."
        ),
    )

    def __init__(self, *args, user, **kwargs):
        from governance import window

        kwargs.setdefault("auto_id", "vote_%s")
        if not args and "initial" not in kwargs:
            kwargs["initial"] = WindowForm.initial_for()
        super().__init__(*args, **kwargs)
        self.fields["meeting"].queryset = _coming_owner_meetings(user)
        from governance import vote_types

        self.fields["vote_type"].choices = [("", "Choose the type of vote")] + [
            (key, _type_label(key, label)) for key, label in vote_types.TYPES
        ]
        days = window.min_open_days()
        self.fields["closes_at"].help_text = (
            f"At least {days} day{'s' if days != 1 else ''} after it opens. "
            "Voting closes by itself at this time."
        )

    def clean(self):
        data = super().clean()
        opens_at, closes_at = data.get("opens_at"), data.get("closes_at")
        if opens_at and closes_at and closes_at <= opens_at:
            self.add_error("closes_at", "Voting must close after it opens.")
        return data


class ElectionForm(forms.Form):
    title = forms.CharField(max_length=200, help_text="For example: 2027 board election.")
    seats = forms.IntegerField(label="Seats open", min_value=1, max_value=15, initial=2)
    term_years = forms.IntegerField(label="Term (years)", min_value=1, max_value=6, initial=2)
    meeting = _MeetingChoice(
        label="At meeting", queryset=Meeting.objects.none(), required=False, empty_label="(none)"
    )
    citation = forms.CharField(
        label="Authority",
        max_length=200,
        required=False,
        help_text="The section of the Bylaws or Declaration, for example Bylaws §3.2.",
    )
    nominations_close_at = forms.DateTimeField(
        label="Nominations close on",
        widget=_when_widget(),
        help_text="Voting can be opened only after this. It can be moved later, never earlier.",
    )

    def __init__(self, *args, user, **kwargs):
        kwargs.setdefault("auto_id", "election_%s")
        super().__init__(*args, **kwargs)
        self.fields["meeting"].queryset = Meeting.objects.for_user(user).filter(
            status=MeetingStatus.SCHEDULED
        )


def _survey_form(data=None):
    from governance.survey_views import SurveyForm

    if data is not None:
        return SurveyForm(data, auto_id="survey_%s")
    today = timezone.localdate()
    return SurveyForm(
        initial={"opens_on": today, "closes_on": today + datetime.timedelta(days=14)},
        auto_id="survey_%s",
    )


def _shown(request) -> dict[str, bool]:
    user = request.user
    can_votes = policy.can(user, "vote.view")
    can_surveys = policy.can(user, "survey.view")  # tenants too (surveys for residents)
    return {
        "votes": can_votes and features.enabled("votes", request),
        "elections": can_votes and features.enabled("elections", request),
        "surveys": can_surveys and features.enabled("surveys", request),
    }


# Row words (b067): what waits for this person, and what they only read.
WAITING_BALLOT = "Waiting for your ballot"
OWNERS_ONLY = "Only owners vote: you can read it"


def _vote_row(v: Vote, user) -> dict:
    voted = services.my_ballots(v, user)
    meta = ["Informal poll (from before polls became surveys)"] if v.kind != VoteKind.FORMAL else []
    if not meta:
        # D-MENUS: the kind and "binding" on every row (votes and surveys
        # share one page, never one kind).
        meta.append("Formal vote (binding)")
    if v.closes_at and v.status != VoteStatus.CLOSED:
        if v.opens_at and v.status == VoteStatus.OPEN and v.opens_at > timezone.now():
            meta.append(f"opens {window.when(v.opens_at)}")
        meta.append(f"vote by {window.when(v.closes_at)}")
    if voted:
        who = "Your proxy holder" if voted[0].by_proxy else "You"
        meta.append(
            "Your ballot was recorded"
            if v.secret
            else f"{who} voted on {timezone.localtime(voted[0].cast_at):%b %-d, %Y}"
        )
    waiting = False
    if v.status == VoteStatus.OPEN:
        if services.ballot_choices_for(v, user)["can_vote"]:
            # The same test as My items' ballot row (b067: "waiting for you").
            meta.append(WAITING_BALLOT)
            waiting = True
        elif not voter_or_staff(v, user):
            meta.append(OWNERS_ONLY)
    return {
        "type": "votes",
        "waiting": waiting,
        "icon": "vote",
        "title": v.title,
        "url": reverse("vote_detail", args=[v.pk]),
        "meta": " · ".join(meta),
        "state": v.status,
        "label": "Opens soon"
        if v.status == VoteStatus.OPEN and v.opens_at and v.opens_at > timezone.now()
        else v.get_status_display(),
        "bucket": "draft"
        if v.status == VoteStatus.DRAFT
        else ("open" if v.kind == VoteKind.FORMAL and v.status == VoteStatus.OPEN else "past"),
        "when": v.created_at,
    }


def _amendment_row(b, user) -> dict:
    """One row for an amendment ballot: all its questions together."""
    from governance import amendments

    state = amendments.state(b)
    count = len(amendments.amendments(b))
    meta = [f"Amendment ballot (binding) · {count} amendment{'s' if count != 1 else ''}"]
    waiting = False
    if state == "open":
        meta.append(f"vote by {window.when(b.closes_at)}")
        page = amendments.ballot_page(b, user)
        if page["can_vote"]:
            meta.append(WAITING_BALLOT)
            waiting = True
        elif any(r["mine"] for r in page["rows"]):
            meta.append("Your ballot was recorded")
        elif not policy.roles_for(user).owned_lot_ids and not policy.can(user, "vote.manage"):
            meta.append(OWNERS_ONLY)
    return {
        "type": "votes",
        "waiting": waiting,
        "icon": "vote",
        "title": b.title,
        "url": amendments.page_url(b),
        "meta": " · ".join(meta),
        "state": state,
        "label": amendments.STATE_LABELS[state],
        "bucket": {"draft": "draft", "open": "open"}.get(state, "past"),
        "when": b.created_at,
    }


ELECTION_LIST_LABELS = {
    ElectionState.NOMINATIONS: "Open",
    ElectionState.VOTING: "Open",
    ElectionState.CLOSED: "Closed",
    ElectionState.CERTIFIED: "Certified",
}


def _board_next(row: dict, target) -> str:
    """WD-BOARD-021: the next board action for a row of Manage votes and
    surveys ("" when nothing waits on the board)."""
    state = row["state"]
    from governance.models_amendments import AmendmentBallot

    if isinstance(target, AmendmentBallot):
        return {
            "draft": "Next for the board: finish the amendments, name the teller and open it",
            "open": "Waiting for owners to vote",
            "counting": "Waiting for the teller to certify the count",
        }.get(state, "")
    if row["type"] == "votes":
        if state == VoteStatus.DRAFT:
            return "Next for the board: finish the draft and open it"
        if state == VoteStatus.OPEN:
            if target.closes_at and target.closes_at <= timezone.now():
                return "Next for the board: close it and read the results"
            return "Waiting for owners to vote"
        return ""
    if row["type"] == "elections":
        if election_services.called_off(target):
            return "Next for the board: move it to the new meeting"
        return {
            ElectionState.NOMINATIONS: "Waiting for nominations",
            ElectionState.VOTING: "Waiting for owners to vote",
            ElectionState.CLOSED: "Next for the board: certify the results",
        }.get(state, "")
    return {
        "draft": "Next for the board: add the questions and open it",
        "scheduled": "Opens by itself on its start date",
        "open": "Waiting for answers",
    }.get(state, "")


def _with_board_columns(rows: list[dict]) -> list[dict]:
    """Turnout so far and the next board action, for Manage votes and
    surveys only (counts, never choices: window.turnout)."""
    for r in rows:
        target = r["target"]
        r["next"] = _board_next(r, target)
        if r["bucket"] == "draft" or r["state"] in ("scheduled", ElectionState.NOMINATIONS):
            continue
        from governance.models_amendments import AmendmentBallot

        if isinstance(target, AmendmentBallot):
            from governance import amendments

            t = amendments.turnout(target)
            eligible = t["eligible"] or 0
            r["turnout"] = (
                f"{t['voted']} of {eligible} homes have voted"
                f" ({round(100 * t['voted'] / eligible) if eligible else 0}%)"
            )
            continue
        r["turnout"] = window.turnout_line(window.turnout(target))
    return rows


def _election_row(e: Election, user) -> dict:
    can_vote = bool(election_services.lots_actor_may_vote_for(e, user))
    # Only ballots cast since this person owns the lot (R2-010).
    voted = bool(election_services.my_lots_participation(e, user)[0])
    meta = [f"Board election (binding) · {e.seats} seat{'s' if e.seats != 1 else ''}"]
    if e.state == ElectionState.NOMINATIONS:
        meta.append("taking nominations")
    if e.state == ElectionState.VOTING and e.voting_closes_at:
        if e.voting_opens_at and e.voting_opens_at > timezone.now():
            meta.append(f"opens {window.when(e.voting_opens_at)}")
        meta.append(f"vote by {window.when(e.voting_closes_at)}")
    if can_vote:
        meta.append(WAITING_BALLOT)
    elif voted:
        meta.append("Your ballot was recorded")
    elif e.state in (ElectionState.NOMINATIONS, ElectionState.VOTING) and not voter_or_staff(
        e, user
    ):
        meta.append(OWNERS_ONLY)
    return {
        "type": "elections",
        "waiting": can_vote,
        "icon": "users",
        "title": e.title,
        "url": reverse("election_detail", args=[e.pk]),
        "meta": " · ".join(meta),
        "state": e.state,
        # WD-BOARD-021 (0.68.0): one status vocabulary on the list (Draft,
        # Opens soon, Open, Closed, Certified); the stage names stay on the page.
        "label": ELECTION_LIST_LABELS.get(e.state, e.get_state_display()),
        "bucket": "open"
        if e.state in (ElectionState.NOMINATIONS, ElectionState.VOTING)
        else "past",
        "when": e.created_at,
    }


def _survey_row(s, user) -> dict:
    responded = surveys.has_responded(s, user)
    meta = [
        f"Survey for the {s.committee.name} committee (not binding)"
        if s.committee_id
        else "Survey (not binding)"
    ]
    if s.phase == "scheduled":
        meta.append(f"opens {_short(s.opens_on)}")
    meta.append("closed" if s.phase == "closed" else f"closes {_short(s.closes_on)}")
    if s.anonymous:
        meta.append("anonymous")
    if responded:
        meta.append(f"You answered on {responded:%b %-d, %Y}")
    waiting = False
    if not responded and s.phase == "open" and surveys.can_respond(s, user):
        meta.append("Waiting for your answer")
        waiting = True
    return {
        "type": "surveys",
        "waiting": waiting,
        "icon": "list",
        "title": s.title,
        "url": reverse("survey_detail", args=[s.pk]),
        "meta": " · ".join(meta),
        "state": s.phase,
        "label": s.phase_label,
        "bucket": "draft"
        if s.phase == "draft"
        else ("open" if s.phase in ("open", "scheduled") else "past"),
        "when": s.created_at,
    }


def voting_waiting(request) -> int:
    """How many open votes, elections and surveys wait for this person's
    ballot or answer: My items' homeowner-side Voting rows, the list that
    the menu badge and the dashboard's "Votes and surveys" row count (b067)."""
    from core import my_items

    return sum(
        1
        for i in my_items.items_for_request(request)
        if i.nav == "voting" and i.side == my_items.HOME
    )


def _short(value) -> str:
    return short_date(value)


def _rows(request, shown: dict[str, bool], manage: bool = True) -> list[dict]:
    user = request.user
    rows: list[dict] = []

    def add(row, target):
        row["target"] = target  # for the board's columns (_with_board_columns)
        rows.append(row)

    if shown["votes"]:
        # An amendment ballot's questions are one row: the ballot (2026-12-18).
        votes = Vote.objects.filter(amendment__isnull=True)
        if not (manage and policy.can(user, "vote.manage")):
            votes = votes.exclude(status=VoteStatus.DRAFT)
        for v in votes[:200]:
            add(_vote_row(v, user), v)
        from governance import amendments

        ballots = amendments.visible_ballots(user)
        if not manage:
            ballots = ballots.exclude(status="draft")
        for b in ballots[:100]:
            add(_amendment_row(b, user), b)
    if shown["elections"]:
        for e in Election.objects.select_related("meeting")[:100]:
            add(_election_row(e, user), e)
    if shown["surveys"]:
        for s in surveys.visible_surveys(user)[:200]:
            if manage or s.phase != "draft":
                add(_survey_row(s, user), s)
    rows.sort(key=lambda r: r["when"], reverse=True)
    return rows


def _proxy_meetings(user) -> list[dict]:
    """Coming owners' meetings (and meetings with an election) where this
    owner can give a proxy, and whether they already have."""
    if not policy.can(user, "vote.cast"):
        return []
    from core.dashboard import proxy_meetings

    meetings = {m.pk: m for m in _coming_owner_meetings(user)[:5]}
    for m in proxy_meetings(user):
        meetings.setdefault(m.pk, m)
    if not meetings:
        return []
    owned = policy.roles_for(user).owned_lot_ids
    given = set(
        Proxy.objects.for_user(user)
        .filter(meeting_id__in=meetings, revoked_at__isnull=True, lot_id__in=owned)
        .values_list("meeting_id", flat=True)
    )
    return [
        {"meeting": m, "given": m.pk in given}
        for m in sorted(meetings.values(), key=lambda m: m.starts_at)
    ]


def _owner_view(request) -> bool:
    """Homeowner Mode's Voting (D116): see and cast votes, read results. Someone
    with a board or staff role gets creating, drafts and reviewing on "Manage
    voting" (Board Mode) instead; a committee member without such a role keeps
    their survey tools here (the committee tools stay on the homeowner side)."""
    from core import navigation

    return navigation.has_modes(policy.roles_for(request.user).groups)


def render_voting(
    request,
    *,
    open_panel: str = "",
    forms_: dict | None = None,
    status=200,
    manage: bool = False,
):
    user = request.user
    owner_view = _owner_view(request) and not manage
    shown = _shown(request)
    if not policy.can(user, "vote.view") and not policy.can(user, "survey.view"):
        policy.require(user, "vote.view")
    if not any(shown.values()):
        raise Http404
    kind = request.GET.get("type", "")
    if kind not in TYPES or not shown[kind]:
        kind = ""
    # Open = what people can act on now (or is scheduled to open); drafts are
    # the board's own list, never under Open (WT-012).
    can_draft = (policy.can(user, "vote.manage") or surveys.can_manage(user)) and not owner_view
    bucket = request.GET.get("status") or "open"
    if bucket not in ("open", "past") and not (bucket == "drafts" and can_draft):
        bucket = "open"
    past = bucket == "past"
    all_rows = _rows(
        request, {k: v and (not kind or k == kind) for k, v in shown.items()}, not owner_view
    )
    want = {"open": "open", "past": "past", "drafts": "draft"}[bucket]
    rows = [r for r in all_rows if r["bucket"] == want]
    if manage:
        rows = _with_board_columns(rows)
    rows.sort(key=lambda r: (r["state"] not in ("open", "voting", "nominations"),))
    forms_ = forms_ or {}
    can_vote_manage = policy.can(user, "vote.manage") and not owner_view
    new = {
        "vote": shown["votes"] and can_vote_manage,
        "election": shown["elections"] and can_vote_manage,
        "survey": shown["surveys"] and surveys.can_manage(user) and not owner_view,
    }
    panel = open_panel or request.GET.get("new", "")
    context = {
        "rows": rows,
        # D-MENUS (owner 2026-12-02): one name for every role, "Votes and
        # surveys" to read and cast, "Votes and surveys" for the
        # board; the board's list filtered to surveys (the Publish & decide
        # overview's Surveys tile) keeps its "Surveys" heading.
        "heading": ("Surveys" if kind == "surveys" else nav_labels.MANAGE_VOTING)
        if manage
        else nav_labels.voting_label(user),
        "read_only_voting": not manage and nav_labels.read_only_voting(user),
        "manage": manage,
        # A board member in Homeowner Mode is pointed to Board Mode for creating.
        "manage_hint": owner_view and (policy.can(user, "vote.manage") or surveys.can_manage(user)),
        "open_count": sum(1 for r in all_rows if r["bucket"] == "open"),
        # "Waiting for you" (b067, WD-HOME-003): the open ones that wait for
        # this person's ballot or answer, the same number as the menu badge
        # and the dashboard's "Votes and surveys" row (core.my_items).
        "waiting_count": voting_waiting(request) if not manage else 0,
        "draft_count": sum(1 for r in all_rows if r["bucket"] == "draft"),
        "can_draft": can_draft,
        "bucket": bucket,
        "status_q": "" if bucket == "open" else f"status={bucket}",
        "past": past,
        "kind": kind,
        "shown": shown,
        "type_links": [
            (t, {"votes": "Votes", "elections": "Elections", "surveys": "Surveys"}[t])
            for t in TYPES
            if shown[t]
        ],
        "new": new,
        "open_panel": panel if new.get(panel) else "",
        "vote_form": forms_.get("vote") or (VoteForm(user=user) if new["vote"] else None),
        "election_form": forms_.get("election")
        or (ElectionForm(user=user) if new["election"] else None),
        "survey_form": forms_.get("survey") or (_survey_form() if new["survey"] else None),
        # WP-BOARD-021 (0.68.0): giving a proxy is an owner's action: on
        # Votes and surveys, never above the board's list.
        "proxy_meetings": [] if manage else _proxy_meetings(user),
    }
    return render(request, "governance/voting.html", context, status=status)


def _manage_perm(user) -> None:
    if not (policy.can(user, "vote.manage") or surveys.can_manage(user)):
        policy.require(user, "vote.manage")


def _to_voting(kind: str):
    return redirect(f"{reverse('voting')}?type={kind}")


@login_required
def voting(request):
    return render_voting(request)


@login_required
def voting_manage(request):
    """Board Mode's voting tools (D116): create votes, elections and surveys,
    their drafts, tallies and certification (each on its own page). Needs the
    same permissions as before: the mode changes nothing about who may."""
    _manage_perm(request.user)
    return render_voting(request, manage=True)


@login_required
def votes(request):
    """Old list URL: GET goes to Voting (votes); POST creates a formal vote."""
    policy.require(request.user, "vote.view")
    if request.method != "POST":
        return _to_voting("votes")
    policy.require(request.user, "vote.manage")
    form = VoteForm(request.POST, user=request.user)
    if form.is_valid():
        data = dict(form.cleaned_data)
        data["options"] = data["options"].splitlines()
        try:
            vote = services.create_vote(
                kind=VoteKind.FORMAL, actor=request.user, request=request, **data
            )
        except services.GovernanceError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Vote created as a draft.")
            return redirect("vote_detail", pk=vote.pk)
    return render_voting(request, open_panel="vote", forms_={"vote": form}, manage=True)


@login_required
def elections(request):
    """Old list URL: GET goes to Voting (elections); POST creates one."""
    policy.require(request.user, "vote.view")
    if request.method != "POST":
        return _to_voting("elections")
    policy.require(request.user, "vote.manage")
    form = ElectionForm(request.POST, user=request.user)
    if form.is_valid():
        try:
            election = election_services.create_election(
                actor=request.user, request=request, **form.cleaned_data
            )
        except election_services.ElectionError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Election created: nominations are open.")
            return redirect("election_detail", pk=election.pk)
    return render_voting(request, open_panel="election", forms_={"election": form}, manage=True)


@login_required
def surveys_list(request):
    """Old list URL: GET goes to Voting (surveys); POST creates a draft."""
    policy.require(request.user, "survey.view")
    if request.method != "POST":
        return _to_voting("surveys")
    policy.require(request.user, "survey.manage")
    form = _survey_form(request.POST)
    if form.is_valid():
        try:
            survey = surveys.create_survey(actor=request.user, request=request, **form.cleaned_data)
        except surveys.SurveyError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Survey created as a draft. Now add its questions.")
            return redirect("survey_detail", pk=survey.pk)
    return render_voting(request, open_panel="survey", forms_={"survey": form}, manage=True)
