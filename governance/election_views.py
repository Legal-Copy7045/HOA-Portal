"""Elections, proxies, quorum and written-consent pages."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from community.models import BoardSeat, Lot, Ownership, Person
from core import policy
from core.scoping import system_access
from governance import elections
from governance.models import (
    OWNER_MEETING_KINDS,
    Candidate,
    ConsentRequest,
    Election,
    ElectionState,
    Meeting,
    Proxy,
)


def _flash(request, fn, ok):
    from governance import statute_rules
    from governance.services import GovernanceError

    try:
        result = fn()
    except (elections.ElectionError, statute_rules.StatuteError, GovernanceError) as exc:
        messages.error(request, str(exc))
        return None
    messages.success(request, ok)
    return result


# --- Elections --------------------------------------------------------------------------


def _owner_choices():
    """Owners to nominate, by name with their home (owner 2026-11-30): homes
    and the names of their owners on the deed are public within the community
    (the owner's decision on the home picker, which superseded SEC-010's
    "addresses only"); contact details stay private. One row per current
    owner, so each co-owner can be nominated."""
    with system_access("nomination choices"):
        rows = (
            Ownership.objects.active()
            .select_related("person", "lot")
            .order_by("person__display_name", "lot__street_address")
        )
        seen: dict[int, dict] = {}
        for o in rows:
            entry = seen.setdefault(o.person_id, {"person": o.person, "homes": []})
            entry["homes"].append(o.lot.label)
    return [
        {"pk": e["person"].pk, "label": f"{e['person'].display_name} ({', '.join(e['homes'])})"}
        for e in seen.values()
    ]


def _owned_homes():
    """Homes with a current owner, by street address: a proxy is given to
    "the owner at <address>" (D96)."""
    with system_access("homes with owners"):
        lot_ids = set(Ownership.objects.active().values_list("lot_id", flat=True))
        return list(Lot.objects.filter(pk__in=lot_ids).order_by("street_address", "number"))


@login_required
def election_detail(request, pk):
    policy.require(request.user, "vote.view")
    election = get_object_or_404(Election, pk=pk)
    return _render_election(request, election)


@login_required
def election_who_voted_csv(request, pk):
    from governance import window

    policy.require(request.user, "vote.turnout")
    election = get_object_or_404(Election, pk=pk)
    if election.state == ElectionState.NOMINATIONS:
        raise Http404
    return window.export_who_has_voted(election, actor=request.user, request=request)


def _render_election(
    request, election, *, window_form=None, extend_form=None, nominations_form=None, status=200
):
    from governance import window
    from governance.voting_views import ExtendForm, NominationsCloseForm, WindowForm

    user = request.user
    can_manage = policy.can(user, "vote.manage")
    me = elections._person(user)
    candidates = list(
        Candidate.objects.unscoped("render election: candidates")
        .filter(election=election)
        .select_related("person")
    )
    # The board's view of nominees who have not answered (0.60.0): a
    # reminder at most once a day; a board member who stands in the election
    # takes no step for the other nominees (D87), unless all of them stand (D-ALL-STAND).
    i_stand = me is not None and elections.is_candidate(user, election)
    all_stand = (
        can_manage
        and i_stand
        and election.state != ElectionState.CERTIFIED
        and elections.whole_board_stands(election)
    )
    may_act = can_manage and (not i_stand or all_stand)
    board_acts = may_act and election.state == ElectionState.NOMINATIONS
    for c in candidates:
        c.election = election
        c.remind_ok = board_acts and elections.can_remind(c)
    unaccepted = sum(1 for c in candidates if not c.accepted and not c.withdrawn)
    my_lots = elections.lots_actor_may_vote_for(election, user)
    from governance.services import mark_shared_homes

    mark_shared_homes([row["lot"] for row in my_lots])  # one ballot per home (0.60.0)
    show_results = election.state == ElectionState.CERTIFIED or (
        can_manage and election.state == ElectionState.CLOSED
    )
    # That a ballot was cast for my lot (never what it chose: D21), and only
    # mine if cast since I own the lot (BUG-004).
    recorded, cast_before_me = elections.my_lots_participation(election, user)
    meeting_ahead = (
        election.meeting
        if election.meeting_id
        and election.state in (ElectionState.NOMINATIONS, ElectionState.VOTING)
        and election.meeting.status == "scheduled"
        and policy.can(user, "vote.cast")
        else None
    )
    called_off = elections.called_off(election)
    context = window.page_context(election, user)
    from governance import statute_rules

    context.update(
        {
            # § 5308(d) pre-election session (0.95.0, D-STATUTE-0.95)
            "session_requests": statute_rules.requests(election),
            "session": statute_rules.current_session(election),
            "session_required": statute_rules.session_required(election),
            "session_earliest": statute_rules.earliest_voting(election),
            "session_mine": statute_rules.can_request(user, election),
            "session_board": statute_rules.board_may_schedule(user, election),
            "session_days": statute_rules.SESSION_DAYS,
            "window_form": window_form
            or (
                WindowForm(initial=WindowForm.initial_for())
                if can_manage and election.state == ElectionState.NOMINATIONS
                else None
            ),
            "can_election_history": policy.can(user, "election.history"),
            "extend_form": extend_form or ExtendForm(),
            "extend_open": extend_form is not None,
            "who_voted_url": reverse("election_who_voted_csv", args=[election.pk]),
        }
    )
    return render(
        request,
        "governance/election_detail.html",
        context
        | {
            "e": election,
            "candidates": candidates,
            "me": me,
            "can_manage": can_manage,
            "all_stand": all_stand,
            "called_off": called_off,
            "new_meetings": elections.new_meeting_choices(election)
            if called_off and may_act
            else [],
            "may_act": may_act,
            "board_acts": board_acts,
            "nominations_open": elections.nominations_open(election),
            "nominations_form": nominations_form
            or (NominationsCloseForm() if board_acts else None),
            "nominations_form_open": nominations_form is not None,
            "unaccepted": unaccepted,
            "can_nominate": elections.nominations_open(election)
            and (policy.can(user, "vote.cast") or can_manage),
            "owners": _owner_choices() if election.state == ElectionState.NOMINATIONS else [],
            "my_lots": my_lots,
            "recorded": recorded,
            "cast_before_me": cast_before_me,
            "proxy_meeting": meeting_ahead,
            "ballot": elections.ballot_candidates(election),
            "tally": elections.tally(election) if show_results else None,
            "results": election.results.select_related("candidate__person")
            if election.state == ElectionState.CERTIFIED
            else [],
        },
        status=status,
    )


@login_required
@require_POST
# A ballot needs only the signed-in session (D168 withdrew D29's re-authentication).
def election_action(request, pk, action):
    election = get_object_or_404(Election, pk=pk)
    user = request.user
    if action == "nominate":
        me = elections._person(user)
        if request.POST.get("person"):
            raw = request.POST["person"]
            with system_access("nominee"):
                ownership = (
                    Ownership.objects.active()
                    .filter(person_id=int(raw) if raw.isdecimal() else 0)
                    .select_related("person")
                    .first()
                )
            # Only a current owner may be named (a hostile id is a 404).
            if ownership is None:
                raise Http404
            person = ownership.person
        elif me is not None:
            person = me
        else:
            raise Http404
        _flash(
            request,
            lambda: elections.nominate(
                election, person=person, statement=request.POST.get("statement", ""), actor=user
            ),
            "Nominated. The nominee must accept before appearing on the ballot.",
        )
    elif action in ("accept", "withdraw", "remind"):
        raw = request.POST.get("candidate", "")
        candidate = get_object_or_404(
            Candidate.objects.unscoped("election action: candidates"),
            pk=int(raw) if raw.isdecimal() else 0,
            election=election,
        )
        if action == "remind":
            _flash(
                request,
                lambda: elections.remind_nominee(candidate, actor=user, request=request),
                "Reminder sent.",
            )
        elif action == "accept":
            _flash(
                request,
                lambda: elections.accept_nomination(
                    candidate, actor=user, statement=request.POST.get("statement"), request=request
                ),
                "Nomination accepted.",
            )
        else:
            me = elections._person(user)
            declining = not candidate.accepted and me is not None and me.pk == candidate.person_id
            _flash(
                request,
                lambda: elections.withdraw_candidate(candidate, actor=user, request=request),
                "Nomination declined. You are not on the ballot." if declining else "Withdrawn.",
            )
    elif action == "sessionask":
        from governance import statute_rules

        raw = request.POST.get("candidate", "")
        candidate = get_object_or_404(
            Candidate.objects.unscoped("election action: candidates"),
            pk=int(raw) if raw.isdecimal() else 0,
            election=election,
        )
        _flash(
            request,
            lambda: statute_rules.request_session(election, candidate, actor=user, request=request),
            "Request recorded. The board schedules the session at least "
            f"{statute_rules.SESSION_DAYS} days before voting opens.",
        )
    elif action == "sessionset":
        from governance import statute_rules

        policy.require(user, "vote.manage")
        _flash(
            request,
            lambda: statute_rules.schedule_session(
                election,
                starts_at=statute_rules.parse_local(request.POST.get("starts_at", "")),
                location=request.POST.get("location", ""),
                join_url=request.POST.get("join_url", ""),
                actor=user,
                request=request,
            ),
            "Session scheduled as a special owners' meeting. Send its notice from the meeting.",
        )
    elif action == "open":
        from governance.voting_views import WindowForm

        policy.require(user, "vote.manage")
        form = WindowForm(request.POST)
        if form.is_valid():
            try:
                elections.open_voting(
                    election,
                    opens_at=form.cleaned_data["opens_at"],
                    closes_at=form.cleaned_data["closes_at"],
                    actor=user,
                    request=request,
                )
            except elections.ElectionError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(
                    request, "Voting is open. It closes by itself at its closing time."
                )
                return redirect("election_detail", pk=election.pk)
        return _render_election(request, election, window_form=form)
    elif action == "nominations":
        from governance.voting_views import NominationsCloseForm

        policy.require(user, "vote.manage")
        form = NominationsCloseForm(request.POST)
        if form.is_valid():
            try:
                elections.extend_nominations(
                    election,
                    closes_at=form.cleaned_data["nominations_close_at"],
                    actor=user,
                    request=request,
                )
            except elections.ElectionError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, "Nominations now close later. Nominees are told.")
                return redirect("election_detail", pk=election.pk)
        return _render_election(request, election, nominations_form=form)
    elif action == "close":
        _flash(
            request,
            lambda: elections.close_voting(
                election, actor=user, reason=request.POST.get("reason", ""), request=request
            ),
            "Voting closed.",
        )
    elif action == "extend":
        from governance import window
        from governance.voting_views import ExtendForm

        policy.require(user, "vote.manage")
        form = ExtendForm(request.POST)
        if form.is_valid():
            try:
                window.extend(
                    election,
                    closes_at=form.cleaned_data["closes_at"],
                    reason=form.cleaned_data["reason"],
                    actor=user,
                    request=request,
                )
            except window.WindowError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, "Deadline extended. Owners are told by email.")
                return redirect("election_detail", pk=election.pk)
        return _render_election(request, election, extend_form=form)
    elif action == "move":
        policy.require(user, "vote.manage")
        raw = request.POST.get("meeting", "")
        target = get_object_or_404(
            Meeting.objects.for_user(user).filter(kind__in=OWNER_MEETING_KINDS),
            pk=int(raw) if raw.isdecimal() else 0,
        )
        _flash(
            request,
            lambda: elections.move_to_meeting(election, target, actor=user, request=request),
            f"The election is now at {target.title}. Its nominations, ballots and proxies came "
            "along. Send the meeting's notice, or a second one if it already went out.",
        )
    elif action == "certify":
        _flash(
            request,
            lambda: elections.certify(election, actor=user, request=request),
            "Results certified. Board seats for the elected are proposed.",
        )
    elif action == "ballot":
        _flash(
            request,
            lambda: elections.cast_election_ballot(
                election,
                lot_id=int(request.POST.get("lot") or 0),
                candidate_ids=request.POST.getlist("candidates"),
                actor=user,
                request=request,
            ),
            "Ballot cast. Thank you.",
        )
    else:
        raise Http404
    return redirect("election_detail", pk=election.pk)


# --- Proxies and quorum (on the meeting page) --------------------------------------------


def meeting_extras(user, meeting) -> dict:
    roles = policy.roles_for(user)
    if meeting.kind not in OWNER_MEETING_KINDS:
        # Owners do not vote at board, executive or committee meetings: no
        # proxy form and no owners' quorum (WT-002). A proxy recorded before
        # this rule stays on record (append-only) and is listed so its owner
        # can revoke it and the board can see it has no effect.
        stray = []
        if policy.can(user, "vote.cast") or policy.can(user, "meeting.manage"):
            stray = list(
                Proxy.objects.for_user(user)
                .filter(meeting=meeting, revoked_at__isnull=True)
                .select_related("lot", "holder")
            )
        return {
            "owners_do_not_vote": True,
            "proxies_mine": [p for p in stray if p.lot_id in roles.owned_lot_ids],
            "proxies_without_effect": len(stray) if policy.can(user, "meeting.manage") else 0,
            "quorum": None,
        }
    mine = []
    if policy.can(user, "vote.cast"):
        mine = list(
            Proxy.objects.for_user(user)
            .filter(meeting=meeting, revoked_at__isnull=True)
            .select_related("lot", "holder")
        )
    with system_access("board names"):
        board = list(
            Person.objects.filter(
                pk__in=BoardSeat.objects.active().values_list("person_id", flat=True)
            ).order_by("display_name")
        )
    with system_access("my lots"):
        my_lots = list(Lot.objects.filter(pk__in=roles.owned_lot_ids).order_by("number"))
    return {
        "proxies_mine": [p for p in mine if p.lot_id in roles.owned_lot_ids],
        "proxies_from": elections.proxies_carried_from(meeting) if mine else None,
        "proxies_held": [p for p in mine if p.holder_id == roles.person_id],
        "proxy_board": board,
        "proxy_lots": my_lots,
        "quorum": elections.quorum_status(meeting) if policy.can(user, "meeting.manage") else None,
        **_statute_extras(user, meeting),
    }


def _statute_extras(user, meeting) -> dict:
    """§ 5308(e) recordings and the § 5309(a)(2) quorum record of an owners'
    meeting (0.95.0, D-STATUTE-0.95)."""
    from governance import statute_rules
    from governance.models import MeetingStatus, QuorumAdjournment

    manage = policy.can(user, "meeting.manage")
    started = meeting.starts_at <= timezone.now() and meeting.status != MeetingStatus.CANCELLED
    with system_access("quorum adjournment"):
        adjourned = (
            QuorumAdjournment.objects.filter(from_meeting=meeting)
            .select_related("to_meeting")
            .first()
        )
    targets = []
    if manage and policy.can(user, "vote.manage") and started and adjourned is None:
        targets = list(
            elections.without_candidate_sessions(
                Meeting.objects.filter(
                    kind__in=OWNER_MEETING_KINDS,
                    status=MeetingStatus.SCHEDULED,
                    starts_at__gt=meeting.starts_at,
                )
            ).order_by("starts_at")[:20]
        )
    return {
        "recordings": statute_rules.recordings(meeting),
        "recording_form": manage and started and statute_rules.may_record(meeting),
        "recording_months": statute_rules.RECORDING_MONTHS,
        "adjourned": adjourned,
        "adjourn_targets": targets,
    }


@login_required
@require_POST
def proxy_grant(request, pk):
    meeting = get_object_or_404(Meeting.objects.for_user(request.user), pk=pk)
    lot = get_object_or_404(
        Lot.objects.unscoped("own lot checked by service"), pk=request.POST.get("lot") or 0
    )
    holder = None
    if request.POST.get("holder"):
        holder = get_object_or_404(
            Person.objects.unscoped("board member by id"), pk=request.POST["holder"]
        )
        with system_access("holder must be on the board"):
            if not BoardSeat.objects.active().filter(person=holder).exists():
                raise PermissionDenied
    elif request.POST.get("holder_home", "").strip():
        # "The owner at <address>", picked by street address (D96); a lot
        # number is still accepted. Only homes with an owner, not one's own.
        from community import home_picker

        roles = policy.roles_for(request.user)
        homes = [h for h in _owned_homes() if h.pk not in roles.owned_lot_ids]
        try:
            home = home_picker.resolve(request.POST["holder_home"], homes)
        except home_picker.HomeNotFound as exc:
            messages.error(request, f"Proxy not given. {exc.message}")
            return redirect("meeting_detail", pk=meeting.pk)
        with system_access("proxy holder by home"):
            ownership = (
                Ownership.objects.active()
                .filter(lot_id=home.pk if home else 0)
                .order_by("start_date", "pk")
                .first()
            )
        holder = ownership.person if ownership else None
    if holder is None:
        messages.error(request, "Choose a board member or a home for your proxy.")
    else:
        _flash(
            request,
            lambda: elections.grant_proxy(
                meeting, lot=lot, holder=holder, actor=request.user, request=request
            ),
            "Proxy given. You can revoke it until it is used.",
        )
    return redirect("meeting_detail", pk=meeting.pk)


@login_required
@require_POST
def proxy_revoke(request, pk):
    proxy = get_object_or_404(Proxy.objects.for_user(request.user), pk=pk)
    _flash(
        request,
        lambda: elections.revoke_proxy(proxy, actor=request.user, request=request),
        "Proxy revoked.",
    )
    return redirect("meeting_detail", pk=proxy.meeting_id)


# --- Written consent ---------------------------------------------------------------------


@login_required
def consents(request):
    """Old URL. Written consents are decided on the board agenda now (0.48.0,
    D124): a POST (an old form or bookmark) puts the resolution on the board
    agenda as an item to send for board approval; nothing is sent for
    signatures from here. Earlier consents stay readable on Resolutions."""
    policy.require(request.user, "resolution.record")
    if request.method != "POST":
        return redirect(f"{reverse('resolutions')}#consents")
    from governance import agenda
    from governance.views import ConsentForm, render_resolutions

    form = ConsentForm(request.POST)
    if form.is_valid():
        data = form.cleaned_data
        try:
            item = agenda.add_item(
                title=data["title"],
                kind="policy",
                needs_decision=True,
                motion_text=data["text"],
                description=(f"Authority: {data['citation']}" if data.get("citation") else ""),
                actor=request.user,
                request=request,
            )
        except agenda.AgendaError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(
                request,
                "On the board agenda: send it for board approval there (written consent).",
            )
            return redirect("agenda_item", pk=item.pk)
    return render_resolutions(request, consent_form=form, open_panel="consent")


@login_required
def consent_detail(request, pk):
    policy.require(request.user, "resolution.record")
    consent = get_object_or_404(
        ConsentRequest.objects.unscoped("consent detail: written consents"), pk=pk
    )
    me = elections._person(request.user)
    if request.method == "POST":
        action = request.POST.get("action")
        if action in ("approve", "decline"):
            _flash(
                request,
                lambda: elections.sign_consent(
                    consent, approve=action == "approve", actor=request.user, request=request
                ),
                "Signed.",
            )
        elif action == "withdraw":
            elections.withdraw_consent(consent, actor=request.user, request=request)
        return redirect("consent_detail", pk=consent.pk)
    signed = {
        s.person_id: s for s in consent.signatures.unscoped("consent detail: signatures").all()
    }
    with system_access("consent signers"):
        signers = [(p, signed.get(p.pk)) for p in consent.signers.order_by("display_name")]
    return render(
        request,
        "governance/consent_detail.html",
        {
            "c": consent,
            "signers": signers,
            "can_sign": consent.state == "open"
            and me is not None
            and any(p.pk == me.pk and s is None for p, s in signers),
        },
    )
