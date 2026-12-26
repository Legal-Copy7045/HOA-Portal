"""Pages of the guided meeting (0.71.0 part C, D-LIVE).

* ``meeting_live``: the board's live page (board members act; the manager
  only reads). ``?part=1`` returns only the region the page refreshes every
  few seconds, so every board screen follows the chair.
* ``meeting_live_action``: every change, by POST; each service checks who
  may do it (``core.policy``, the chair, own matters, the check-in).
* ``meeting_live_status``: what owners watching see ("Now discussing", the
  results), refreshed the same way.
* ``meeting_present``: the screen-share window (board and manager only):
  read-only, no menus, no personal data beyond the board's open vote.
* ``phone_votes``: a member confirms or disputes the votes the chair
  recorded for them by phone; other board members settle disputes.
"""

from __future__ import annotations

import datetime
import re

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.views.decorators.http import require_POST

from community.models import Person
from core import policy
from core.scoping import system_access
from governance import agenda, attendance_log, checkin, live_chair
from governance import live_meeting as live
from governance import live_minutes as minutes_service
from governance.models import DisputeOutcome, Meeting

# The meeting's check-in code: "<minute>.<hex mac>" (governance.checkin).
CODE_RE = re.compile(r"\d+\.[0-9a-f]+")

ACTIONS = (
    "start",
    "check_in",
    # 0.131 meetings (owner 2026-12-17): confirm it's you before the
    # meeting, the big Next button and the private item's offer.
    "confirm",
    "take",
    "offer_cancel",
    "take_chair",
    "item",
    "phase",
    "amend",
    "open_vote",
    "cast",
    "close_vote",
    "withdraw_vote",
    "phone_present",
    "phone_vote",
    "end",
    # 0.90.0, the chair's live meeting (D195)
    "save_item",
    "save_general",
    "owner_vote",
    "table",
    "no_action",
    "floor",
    "forward",
    "action_add",
    "walk_in",
    "end_review",
    # D-LIVE-MOTION (owner 2026-12-13): a discussion-only item becomes a motion
    "make_motion",
)
# Autosaves answer the page's script in JSON instead of redirecting.
AUTOSAVE = ("save_item", "save_general")


def _board_meeting(request, pk):
    """Board and manager only (agenda.view); everyone else 404."""
    if not policy.can(request.user, "agenda.view"):
        raise Http404
    return get_object_or_404(Meeting.objects.for_user(request.user), pk=pk)


@login_required
def meeting_live(request, pk):
    meeting = _board_meeting(request, pk)
    # Owner 2026-12-16: the live page open counts as present.
    attendance_log.seen(meeting, request.user, request)
    ctx = {
        "m": meeting,
        **live.board_page(meeting, request.user, request),
        "choices": live.CHOICES,
    }
    template = (
        "governance/live/_board.html" if request.GET.get("part") else "governance/live/board.html"
    )
    return render(request, template, ctx)


@login_required
def meeting_live_forward(request, pk):
    """The chair's "Bring forward an item" page (D-FORWARD): its own page,
    not part of the region that refreshes every few seconds. Board and
    manager reach it (404 for everyone else); only the chair of the running
    meeting gets the choices, and the POST goes through ``forward``."""
    meeting = _board_meeting(request, pk)
    return render(
        request,
        "governance/live/forward.html",
        {
            "m": meeting,
            "forward": live_chair.forward_options(meeting, request.user),
            "note": agenda.FORWARD_NOTE,
        },
    )


def _person_from_post(request) -> Person:
    try:
        pk = int(request.POST.get("person", ""))
    except ValueError:
        raise live.LiveMeetingError("Choose a board member.") from None
    with system_access("live meeting: a serving board member"):
        person = Person.objects.filter(pk=pk).first()
    if person is None:
        raise live.LiveMeetingError("Choose a board member.")
    return person


@login_required
@require_POST
def meeting_live_action(request, pk, action):
    meeting = _board_meeting(request, pk)
    if action not in ACTIONS:
        raise Http404
    user, post = request.user, request.POST
    done = {
        "start": "The meeting has started.",
        "check_in": "You can vote on this device for this meeting.",
        "confirm": "Thanks: your sign-in now covers this meeting on this device.",
        "take": "",
        "offer_cancel": "",
        "take_chair": "You are the chair.",
        "item": "",
        "phase": "",
        "amend": "Motion amended.",
        "open_vote": "Vote open.",
        "cast": "",
        "close_vote": "Vote closed.",
        "withdraw_vote": "Vote withdrawn.",
        "phone_present": "Marked present by phone.",
        "phone_vote": "",
        "end": "The meeting has ended and is marked held.",
        "save_item": "",
        "save_general": "",
        "owner_vote": "The board is asked to approve sending this question to an owner vote.",
        "table": "Tabled to the next meeting.",
        "no_action": "Marked: no action needed.",
        "floor": "Item added from the floor.",
        "forward": "Item brought forward from the floor. It is now on this meeting's agenda.",
        "action_add": "Action item added.",
        "walk_in": "Added to the attendance.",
        "end_review": "The meeting has ended. Review the minutes.",
        "make_motion": "It's a motion now: ask the board to approve it once it is seconded.",
    }[action]
    target = reverse("meeting_live", args=[meeting.pk]) + "#live"
    try:
        if action == "start":
            live.start(meeting, actor=user, request=request)
            # The chair is able to vote at once (open page = can vote).
            live.ensure_checkin(meeting, user, request)
        elif action == "check_in":
            live.check_in(meeting, actor=user, request=request)
        elif action == "confirm":
            if live.confirm_for_meeting(meeting, actor=user, request=request) == "early":
                from_at = live.votes_until(meeting) - datetime.timedelta(
                    hours=live.LIVE_SESSION_HOURS
                )
                done = (
                    "Thanks. That is too early to last the whole meeting: confirm it's you "
                    f"again from {date_format(timezone.localtime(from_at), 'N j, g:i A')}."
                )
        elif action == "take":
            live.take_item(meeting, post.get("item"), actor=user, request=request)
        elif action == "offer_cancel":
            live.cancel_offer(meeting, actor=user, request=request)
        elif action == "take_chair":
            live.take_chair(meeting, actor=user, request=request)
        elif action == "item":
            live.set_current_item(meeting, post.get("item"), actor=user, request=request)
        elif action == "phase":
            live.set_phase(
                meeting, executive=post.get("executive") == "1", actor=user, request=request
            )
        elif action == "amend":
            live.amend_motion(meeting, post.get("motion", ""), actor=user, request=request)
        elif action == "open_vote":
            live.open_vote(meeting, actor=user, request=request)
        elif action == "cast":
            live.cast(
                meeting,
                post.get("choice", ""),
                decision_id=post.get("decision") or None,
                actor=user,
                request=request,
            )
        elif action == "close_vote":
            live.close_vote(meeting, actor=user, request=request)
        elif action == "withdraw_vote":
            live.withdraw_vote(meeting, actor=user, request=request)
        elif action == "phone_present":
            live.mark_present_by_phone(
                meeting, _person_from_post(request), actor=user, request=request
            )
        elif action == "phone_vote":
            live.record_phone_vote(
                meeting,
                _person_from_post(request),
                post.get("choice", ""),
                decision_id=post.get("decision") or None,
                actor=user,
                request=request,
            )
        elif action == "end":
            # 0.90.0 review B-3: the legacy "end" ends and assembles too.
            live_chair.end_and_review(meeting, actor=user, request=request)
            target = reverse("live_minutes", args=[meeting.pk])
        elif action == "save_item":
            live_chair.save_item(
                meeting,
                post.get("item"),
                notes=post.get("notes") if "notes" in post else None,
                motion=post.get("motion") if "motion" in post else None,
                record_outcome=post.get("record_outcome") if "record_outcome" in post else None,
                actor=user,
                request=request,
            )
        elif action == "save_general":
            live_chair.save_general(
                meeting,
                post.get("general", ""),
                private={"0": False, "1": True}.get(post.get("private", "")),
                actor=user,
                request=request,
            )
        elif action == "owner_vote":
            live_chair.ask_owner_vote(meeting, actor=user, request=request)
        elif action == "table":
            work = live_chair.table(meeting, actor=user, request=request)
            if agenda.UNFINISHED.search(agenda._items().get(pk=work.item_id).motion_text):
                done = (
                    "Tabled. Its motion still has a blank to fill in, so it goes back to the "
                    "Board agenda when the meeting ends, not to the next meeting."
                )
        elif action == "no_action":
            live_chair.no_action(meeting, actor=user, request=request)
        elif action == "floor":
            live_chair.add_from_floor(
                meeting,
                title=post.get("title", ""),
                motion=post.get("motion", ""),
                actor=user,
                request=request,
            )
        elif action == "forward":
            brought = live_chair.bring_forward_many(
                meeting, post.getlist("choice"), actor=user, request=request
            )
            if len(brought) > 1:
                done = (
                    f"{len(brought)} items brought forward from the floor. They are now on "
                    "this meeting's agenda."
                )
        elif action == "action_add":
            live_chair.add_action(
                meeting,
                item_id=post.get("item") or None,
                text=post.get("text", ""),
                assignee_id=post.get("assignee"),
                due_on=_date(post.get("due_on")),
                actor=user,
                request=request,
            )
        elif action == "walk_in":
            checkin.add_walk_in(meeting, post.get("person"), actor=user, request=request)
        elif action == "make_motion":
            live_chair.make_motion(meeting, post.get("motion", ""), actor=user, request=request)
        elif action == "end_review":
            live_chair.end_and_review(meeting, actor=user, request=request)
            target = reverse("live_minutes", args=[meeting.pk])
    except (agenda.AgendaError, checkin.CheckInError) as exc:
        # LiveMeetingError, and the own-matter refusal
        if action in AUTOSAVE and _xhr(request):
            return JsonResponse({"ok": False, "error": str(exc)}, status=400)
        messages.error(request, str(exc))
    else:
        if action in AUTOSAVE and _xhr(request):
            return JsonResponse({"ok": True, "saved": f"Saved {timezone.localtime():%-I:%M %p}"})
        if done:
            messages.success(request, done)
    return redirect(target)


def _xhr(request) -> bool:
    return request.headers.get("X-Requested-With") == "XMLHttpRequest"


def _date(value):
    import datetime

    try:
        return datetime.date.fromisoformat((value or "").strip())
    except ValueError:
        return None


@login_required
def meeting_live_status(request, pk):
    """Owners watching an open meeting: "Now discussing" and the results."""
    policy.require(request.user, "meeting.view")
    meeting = get_object_or_404(Meeting.objects.for_user(request.user), pk=pk)
    attendance_log.seen(meeting, request.user, request)
    return render(
        request,
        "governance/live/_owner.html",
        {"m": meeting, "watch": live.public_view(meeting)},
    )


@login_required
def meeting_present(request, pk):
    """The screen-share window (board and manager only)."""
    meeting = _board_meeting(request, pk)
    ctx = {"m": meeting, "p": live.present_page(meeting, request.user)}
    template = (
        "governance/live/_present.html"
        if request.GET.get("part")
        else "governance/live/present.html"
    )
    return render(request, template, ctx)


@login_required
def phone_votes(request):
    """Votes the chair recorded for me by phone (confirm or dispute), and,
    for the board, disputes waiting to be settled."""
    policy.require(request.user, "agenda.decide")
    if request.method == "POST":
        what = request.POST.get("action", "")
        try:
            if what in ("confirm", "dispute"):
                live.answer_phone_vote(
                    _int(request.POST.get("vote")),
                    confirmed=what == "confirm",
                    note=request.POST.get("note", ""),
                    actor=request.user,
                    request=request,
                )
                messages.success(
                    request,
                    "Confirmed."
                    if what == "confirm"
                    else "Recorded. The board settles it before the minutes are approved.",
                )
            elif what == "resolve":
                live.resolve_dispute(
                    _int(request.POST.get("answer")),
                    outcome=request.POST.get("outcome", ""),
                    note=request.POST.get("note", ""),
                    actor=request.user,
                    request=request,
                )
                messages.success(request, "Dispute settled.")
            else:
                raise Http404
        except agenda.AgendaError as exc:
            messages.error(request, str(exc))
        return redirect("phone_votes")
    return render(
        request,
        "governance/live/phone_votes.html",
        {
            "mine": live.phone_votes_to_answer(request.user),
            "disputes": live.disputes_waiting(request.user),
            "outcomes": DisputeOutcome.choices,
            "choices": live.CHOICES,
        },
    )


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise live.LiveMeetingError("Choose one.") from None


# --- 0.90.0: QR check-in (D196) -----------------------------------------------------------------


def _visible_meeting(request, pk):
    policy.require(request.user, "meeting.view")
    return get_object_or_404(Meeting.objects.for_user(request.user), pk=pk)


@login_required
def meeting_here(request, pk, code):
    """Where the meeting's QR code leads (after sign-in, D79): "I'm here"
    records the name and arrival time, once. A stale or foreign code, or a
    meeting that has ended, is refused."""
    policy.require(request.user, "meeting.arrive")
    meeting = _visible_meeting(request, pk)
    if request.method == "POST":
        posted = request.POST.get("code", "")
        # 0.90.0 review C-7: a code is "<minute>.<hex>"; anything else is a
        # bad request, never an address that can't be built.
        if not CODE_RE.fullmatch(posted) or len(posted) > 80:
            return HttpResponseBadRequest("This check-in code is not valid: scan the code again.")
        try:
            arrival, new = checkin.arrive(
                meeting,
                request.POST.get("code", ""),
                actor=request.user,
                request=request,
                where=request.POST.get("where", ""),
            )
        except checkin.CheckInError as exc:
            messages.error(request, str(exc))
        else:
            at = timezone.localtime(arrival.arrived_at)
            me = checkin._person(request.user)
            name = f", {me.display_name}" if me is not None else ""
            messages.success(
                request,
                f"You're checked in{name}. Welcome."
                if new
                else f"You were already checked in at {at:%-I:%M %p}.",
            )
            # Owner 2026-12-12: straight on to the meeting, for any role: the
            # board and manager to the live page, everyone else to the
            # meeting's own page (owners watching see "Now discussing").
            return redirect(_after_checkin(request.user, meeting))
        return redirect("meeting_here", pk=meeting.pk, code=request.POST.get("code", "-")[:80])
    return render(
        request,
        "governance/live/here.html",
        {
            "m": meeting,
            "code": code[:80],
            "code_ok": checkin.code_ok(meeting, code),
            "open": checkin.is_open(meeting),
            "ended": checkin.ended(meeting),
            "arrival": checkin.my_arrival(meeting, request.user),
            "meeting_url": _after_checkin(request.user, meeting),
            "where": _scan_where(meeting),
        },
    )


def _scan_where(meeting) -> str:
    """Where someone who scans the code is: the room for a meeting held
    only in person, online for an online-only one; not known for both."""
    if meeting.has_place and not meeting.is_online:
        return "room"
    if meeting.is_online and not meeting.has_place:
        return "online"
    return ""


def _after_checkin(user, meeting) -> str:
    """Where a check-in lands: the live meeting page for those who may open
    it (board and manager, D-LIVE), else the meeting's page."""
    if meeting.kind != "committee" and policy.can(user, "agenda.view"):
        return reverse("meeting_live", args=[meeting.pk])
    return reverse("meeting_detail", args=[meeting.pk])


@login_required
def meeting_checkin(request, pk):
    """The check-in screen: the code (changing every minute) and who came.
    Board and owners' meetings: the board and the manager; a committee
    meeting: its chair (who turns the code on), the list for its members."""
    meeting = _visible_meeting(request, pk)
    show = checkin.may_show(request.user, meeting)
    chaired = checkin.committee_chaired(request.user) if meeting.kind == "committee" else []
    runs = checkin.runs(request.user, meeting)
    # Who came is for the person running it, the board and manager, and (a
    # committee meeting) that committee's members; chairing another
    # committee only opens the page to turn one's own code on.
    sees_list = show or runs or checkin.may_see_list(request.user, meeting)
    if not (sees_list or chaired):
        raise Http404
    # Who came, with their homes for the board, the manager and the person
    # running it (owner 2026-12-16: measure homeowner attendance); kept
    # after the meeting as its attendance record.
    rows = checkin.attendance(meeting) if sees_list else []
    show_homes = sees_list and checkin.may_see_homes(request.user, meeting)
    if not show_homes:
        for r in rows:
            r["homes"] = []
    # Owner 2026-12-16: board and owners' meetings show the code only on the
    # screen share (people join from the room or online and scan it there);
    # a committee meeting, which has no screen share, keeps it here.
    committee = meeting.kind == "committee"
    ctx = {
        "m": meeting,
        "show": show and committee and checkin.is_open(meeting),
        "code_on_screen": not committee and show and checkin.is_open(meeting),
        "applies": checkin.applies(meeting),
        "ended": checkin.ended(meeting),
        "arrivals": rows,
        "show_homes": show_homes,
        "summary": checkin.homes_summary(meeting, rows) if show_homes else None,
        "runs": runs,
        "chaired": chaired,
        "qr": None,
    }
    if ctx["show"]:
        from django.conf import settings

        url = settings.PORTAL_BASE_URL + reverse(
            "meeting_here", args=[meeting.pk, checkin.current_code(meeting)]
        )
        ctx["qr"] = checkin.qr_svg(url)
    if ctx["runs"] and not ctx["ended"] and ctx["applies"]:
        ctx["walk_ins"] = checkin.walk_in_choices(meeting)
        ctx["reversible"] = [r for r in rows if r["id"]]
        ctx["here_now"] = [r for r in rows if attendance_log.is_in(meeting, r["person_id"])]
    ctx["log_link"] = bool(rows) and attendance_log.may_read(request.user)
    template = (
        "governance/live/_checkin.html"
        if request.GET.get("part")
        else "governance/live/checkin.html"
    )
    return render(request, template, ctx)


@login_required
@require_POST
def meeting_checkin_action(request, pk, action):
    meeting = _visible_meeting(request, pk)
    try:
        if action in ("code_on", "code_off"):
            checkin.set_committee_code(
                meeting,
                request.POST.get("committee"),
                on=action == "code_on",
                actor=request.user,
                request=request,
            )
            messages.success(
                request, "Check-in code on." if action == "code_on" else "Check-in code off."
            )
        elif action == "left":
            attendance_log.mark_left(
                meeting, request.POST.get("person"), actor=request.user, request=request
            )
            messages.success(request, "Marked as left.")
        elif action == "not_present":
            checkin.not_present(
                meeting,
                request.POST.get("arrival"),
                reason=request.POST.get("reason", ""),
                actor=request.user,
                request=request,
            )
            messages.success(request, "Marked not present: not counted toward quorum.")
        else:
            checkin.add_walk_in(
                meeting, request.POST.get("person"), actor=request.user, request=request
            )
            messages.success(request, "Added to the attendance.")
    except (checkin.CheckInError, attendance_log.AttendanceError) as exc:
        messages.error(request, str(exc))
    return redirect("meeting_checkin", pk=meeting.pk)


@login_required
@require_POST
def meeting_leave(request, pk):
    """ "I'm leaving" (owner 2026-12-16): the attendance log notes the time;
    it changes nothing else (the quorum rule is unchanged)."""
    meeting = _visible_meeting(request, pk)
    try:
        attendance_log.leave(meeting, actor=request.user, request=request)
    except attendance_log.AttendanceError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Thanks for coming. Open the meeting again if you come back.")
    return redirect(_after_checkin(request.user, meeting))


# The join page without JavaScript: the link is offered once this session has joined online.
_JOINED_KEY = "meeting_joined_online_{}"


@login_required
def meeting_join(request, pk):
    """The portal's join page (owner 2026-12-16): what invitations link to,
    instead of the video link. Signing in (D79) tells us who is joining;
    "Join the online meeting" logs them and opens the video link in a new
    window while this one goes on to the meeting; "I'm in the room" (only
    for a meeting with a place) logs them there."""
    meeting = _visible_meeting(request, pk)
    if request.method == "POST":
        where = request.POST.get("where", "")
        try:
            attendance_log.join_by_link(meeting, where=where, actor=request.user, request=request)
        except attendance_log.AttendanceError as exc:
            messages.error(request, str(exc))
            if request.headers.get("X-Requested-With") == "fetch":
                return JsonResponse({"ok": False}, status=400)
            return redirect("meeting_join", pk=meeting.pk)
        if where == "online":
            # Owner 2026-12-20: a redirect to the video link after a form post is blocked by
            # the site's form-action policy (an untitled blank page). The page's script posts
            # in the background and opens the link this answer gives in the window it opened;
            # without the script this page comes back offering the link. The link is given
            # only once the join is logged (review SIR-504), and it is the stored one (https,
            # checked when saved), never one from the request. A login with no person in the
            # directory can't be logged and gets the link as before (review SIR-512).
            fetch = request.headers.get("X-Requested-With") == "fetch"
            state = _join_state(meeting, request.user)
            if state == "out":
                messages.info(
                    request, "The meeting isn't open to join yet. Come back near the start."
                )
                if fetch:
                    return JsonResponse({"ok": False}, status=409)
                return redirect("meeting_join", pk=meeting.pk)
            if state in ("room", "phone"):
                # Already in another way: the log keeps that (reviews SIR-515, SIR-517).
                messages.info(
                    request,
                    "You're checked in in the room. The online link opens too."
                    if state == "room"
                    else "You're logged as attending by phone. The online link opens too.",
                )
            if fetch:
                return JsonResponse({"ok": True, "url": meeting.join_url})
            request.session[_JOINED_KEY.format(meeting.pk)] = True
            return redirect("meeting_join", pk=meeting.pk)
        return redirect(_after_checkin(request.user, meeting))
    return render(
        request,
        "governance/join.html",
        {
            "m": meeting,
            "ended": checkin.ended(meeting),
            "cancelled": meeting.status == "cancelled",
            "early": not attendance_log.join_open(meeting) and not checkin.ended(meeting),
            "meeting_url": _after_checkin(request.user, meeting),
            "me_in": _me_in(meeting, request.user),
            # Only while they are still in (review SIR-504: not after leaving).
            "join_state": _join_state(meeting, request.user),
            "joined_online": meeting.is_online
            and bool(request.session.get(_JOINED_KEY.format(meeting.pk)))
            and _join_state(meeting, request.user) != "out",
        },
    )


def _join_state(meeting, user) -> str:
    """ "none" (a login with no person: can't be logged), "out", or where the
    open visit is: "online", "room", "phone", or "in" for another way in."""
    me = checkin._person(user)
    if me is None:
        return "none"
    where = attendance_log.where_in(meeting, me.pk)
    if where is None:
        return "out"
    return where if where in ("online", "room", "phone") else "in"


def _me_in(meeting, user) -> bool:
    me = checkin._person(user)
    return me is not None and attendance_log.is_in(meeting, me.pk)


@login_required
def meeting_attendance_log(request, pk, fmt):
    """The meeting's attendance log, to keep with the minutes: a PDF or a
    spreadsheet (CSV), for the board and the manager only. Audited by ids."""
    meeting = _visible_meeting(request, pk)
    if not attendance_log.may_read(request.user) or fmt not in ("pdf", "csv"):
        raise Http404
    from django.http import HttpResponse

    from audit.services import record_event
    from documents.attachments import pdf_response

    record_event(
        "meeting.attendance_log_read",
        actor=request.user,
        request=request,
        target=meeting,
        metadata={"meeting_id": meeting.pk, "format": fmt},
    )
    when = timezone.localtime(meeting.starts_at)
    name = f"attendance-{when:%Y-%m-%d}-{meeting.pk}"
    if fmt == "pdf":
        return pdf_response(attendance_log.as_pdf(meeting), f"{name}.pdf")
    response = HttpResponse(attendance_log.as_csv(meeting), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{name}.csv"'
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


# --- 0.90.0: review and publish the minutes (D195) ----------------------------------------------


@login_required
def live_minutes(request, pk):
    """The chair edits the assembled draft, then "Approve now" or "Approve
    at the next meeting"; each board member approves on their own device."""
    if not policy.can(request.user, "minutes.adopt"):
        raise Http404
    meeting = _board_meeting(request, pk)
    typed: list[str] = []
    if request.method == "POST":
        what = request.POST.get("action", "")
        try:
            if what == "edit":
                minutes_service.edit(
                    meeting,
                    text=request.POST.get("text", ""),
                    private=request.POST.get("private"),
                    seen=request.POST.get("seen"),
                    actor=request.user,
                    request=request,
                )
                messages.success(request, "Draft saved.")
            elif what == "send":
                m = minutes_service.send_for_approval(
                    meeting,
                    mode=request.POST.get("mode", ""),
                    seen=request.POST.get("seen"),
                    actor=request.user,
                    request=request,
                )
                messages.success(
                    request,
                    "Sent: each board member approves on their own device."
                    if m.mode == "now"
                    else "Saved as the draft for the next meeting's packet.",
                )
            elif what == "approve":
                m = minutes_service.approve(
                    meeting,
                    sha=request.POST.get("sha", ""),
                    actor=request.user,
                    waits=bool(request.POST.get("waits")),
                    request=request,
                )
                if m.published_at:
                    messages.success(
                        request,
                        "Approved. A majority has approved: the minutes are published and sent "
                        "to owners.",
                    )
                elif getattr(m, "publish_error", ""):
                    messages.warning(request, f"Approved, but not yet published: {m.publish_error}")
                else:
                    messages.success(
                        request,
                        "Approved. They are published once a majority of the board approves.",
                    )
            elif what == "publish":
                minutes_service.publish_now(meeting, actor=request.user, request=request)
                messages.success(request, "Published.")
            elif what == "assemble":
                live_chair.assemble_after_end(meeting, actor=request.user, request=request)
                messages.success(request, "Minutes assembled. Review them below.")
            else:
                raise Http404
        except minutes_service.ChangedSince as exc:
            messages.error(request, str(exc))
            if what == "edit":  # their words, to copy
                typed = [request.POST.get("text", ""), request.POST.get("private", "")]
        except agenda.AgendaError as exc:
            messages.error(request, str(exc))
        if not typed:
            return redirect("live_minutes", pk=meeting.pk)
    return render(
        request,
        "governance/live/minutes.html",
        {
            "m": meeting,
            "typed": "\n\n".join(t for t in typed if t.strip()),
            **minutes_service.review_context(meeting, request.user),
        },
    )


@login_required
def certified_minutes(request, pk):
    """A certified PDF of approved minutes (D-MINUTES-COPY): the Secretary
    confirms who was there and signs; the board and the manager download."""
    from governance import certified_minutes as copies

    meeting = _board_meeting(request, pk)
    if request.method == "POST":
        if not copies.may_sign(request.user):
            raise Http404
        answers = {
            r.person_id: (
                request.POST.get(f"there_{r.person_id}", ""),
                request.POST.get(f"office_{r.person_id}", ""),
            )
            for r in copies.rows_for(meeting)
        }
        try:
            copy = copies.certify(
                meeting,
                answers=answers,
                approval_id=_posted_id(request, "approval"),
                replaces=_posted_id(request, "replaces"),
                listed=request.POST.get("listed", ""),
                actor=request.user,
                request=request,
            )
        except copies.CopyError as exc:
            messages.error(request, str(exc))
            return _certified_page(request, meeting, answers, status=400)
        messages.success(
            request,
            "Signed. The certified copy is ready to download."
            if copies.ready(copy)
            else "Signed. The certified copy can be downloaded once it passes the malware scan.",
        )
        return redirect("certified_minutes", pk=meeting.pk)
    return _certified_page(request, meeting)


def _posted_id(request, name) -> int | None:
    value = request.POST.get(name, "")
    return int(value) if len(value) < 19 and value.isascii() and value.isdigit() else None


def _certified_page(request, meeting, answers=None, *, status=200):
    from core import capacity
    from documents import services as documents
    from governance import certified_minutes as copies
    from governance import vote_record

    approval = copies.approval_of(meeting)
    refusal = copies.refusal(meeting)
    copy = copies.latest(approval)
    may_sign = not refusal and copies.may_sign(request.user)
    rows, words, how, listed = [], "", "", ""
    if may_sign:
        rows = copies.rows_for(meeting)
        listed = copies.shown(rows)
        how = copies.approval_facts(meeting, approval).words
        for r in rows:
            there, office = (answers or {}).get(r.person_id, ("", ""))
            r.present = {"present": True, "absent": False}.get(there, r.present)
            r.left_out = there == "none" if there else r.left_out
            r.suggested = office or r.suggested
        with system_access("certified minutes: the signer's office"):
            office = vote_record._office_on(capacity.person_of(request.user), timezone.localdate())
        words = copies.certificate_words(
            office,
            attached=copies.from_text(meeting, approval) is None,
            day=timezone.localdate(meeting.starts_at),
        )
    return render(
        request,
        "governance/certified_minutes.html",
        {
            "m": meeting,
            "approval": approval,
            "approved_on": copies.approved_on(meeting, approval) if approval else None,
            "refusal": refusal,
            "copy": copy,
            "copy_ready": copy is not None and copies.ready(copy),
            "copy_disposed": copy is not None and documents.disposed(copy.version),
            "copy_until_then": copies.standing_file(approval) if copy is not None else None,
            "attendance": copies.attendance_words(copy) if copy else [],
            "may_sign": may_sign,
            "narrowed": copies.narrowed(request.user),
            "signer": copies.signer_office(),
            "rows": rows,
            "words": words,
            "how": how,
            "listed": listed,
            "verify_on": vote_record.verify_on(),
            "failed": answers is not None,
        },
        status=status,
    )


@login_required
def certified_minutes_file(request, pk):
    from django.http import FileResponse

    from audit.services import record_event
    from documents import services as documents
    from governance import certified_minutes as copies

    meeting = _board_meeting(request, pk)
    copy = copies.latest(copies.approval_of(meeting))
    if copy is None:
        raise Http404
    copy = copies.standing_file(copy.approval) or copy
    if not documents.downloadable(copy.version):
        messages.error(
            request,
            "This file was disposed of under the records retention schedule. Its record is kept."
            if documents.disposed(copy.version)
            else "The certified copy can't be downloaded until it passes a malware scan. "
            "Try again in a few minutes.",
        )
        return redirect("certified_minutes", pk=meeting.pk)
    record_event(
        "meeting.minutes_copy_opened",
        actor=request.user,
        request=request,
        target=meeting,
        metadata={"meeting_id": meeting.pk, "copy_id": copy.pk},
    )
    response = FileResponse(
        copy.version.file.open("rb"),
        as_attachment=True,
        filename=f"certified-minutes-{copy.ref}.pdf",
        content_type="application/pdf",
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
    return response


@login_required
def action_item(request, pk):
    """An action item from a meeting: the person it is assigned to (or the
    board or manager) reads it and marks it done. Anyone else: 404."""
    from governance.models import ActionItem

    action = get_object_or_404(ActionItem.objects.select_related("meeting", "item"), pk=pk)
    # Also for the person it is assigned to: a member who left the board reads it no more.
    if not policy.can(request.user, "meeting.action_items"):
        raise Http404
    if live_chair.action_is_withheld(request.user, action):
        raise Http404
    if request.method == "POST":
        try:
            live_chair.finish_action(action.pk, actor=request.user, request=request)
        except agenda.AgendaError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Action item done.")
        return redirect("action_item", pk=action.pk)
    return render(request, "governance/live/action_item.html", {"a": action})


@login_required
@require_POST
def word_motion(request):
    """The "Word it as a motion" button (owner 2026-12-20): the typed topic back as a formal
    motion, for the board to read and edit in the box. JSON only; nothing is saved."""
    from governance import motion_words

    try:
        motion = motion_words.word(
            request.POST.get("text", ""), actor=request.user, request=request
        )
    except motion_words.MotionWordsError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    return JsonResponse({"ok": True, "motion": motion})
