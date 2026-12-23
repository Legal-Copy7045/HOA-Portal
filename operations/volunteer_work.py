"""The record of work done on a shift or a call (D-VOLUNTEER-KINDS).

Append-only, like a turn's done record: the day, who helped, the time spent,
a note and photos (checked, scanned and re-encoded, so their location is
gone). A shift is recorded by the people running it, who know who came; a
call by them (anyone on the list) or by a helper who said they were coming. A runner who did the
work themselves adds themselves ("the committee covers it").
"""

from __future__ import annotations

import logging

from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.http import Http404
from django.utils import timezone

from audit.services import record_event
from core import policy
from core.scoping import system_access
from operations import volunteer_calls, volunteer_shifts
from operations import volunteering as vol
from operations.volunteering import VolunteerError
from operations.volunteering_models import CallState, VolunteerWorkHelper, VolunteerWorkRecord

logger = logging.getLogger(__name__)


def _helpers_of(records) -> dict[int, list]:
    out: dict[int, list] = {}
    with system_access("volunteering: who helped, for the board side and the helpers"):
        for h in VolunteerWorkHelper.objects.filter(record__in=records).select_related("person"):
            out.setdefault(h.record_id, []).append(h.person)
    return out


def log(activity) -> list[dict]:
    """The activity's work record for the board side, newest first."""
    rows = list(
        VolunteerWorkRecord.objects.filter(activity=activity).select_related("shift", "call")
    )
    people = _helpers_of(rows)
    return [
        {"record": r, "helpers": people.get(r.pk, []), "photos": vol.photos_of(r)} for r in rows
    ]


def record_for(user, pk) -> VolunteerWorkRecord:
    """One record, for its helpers and the board side; or 404."""
    record = VolunteerWorkRecord.objects.select_related("activity").filter(pk=pk).first()
    if record is None:
        raise Http404
    activity = vol.activity_for(user, record.activity_id)
    if vol.sees_board_side(user, activity):
        return record
    pid = vol.person_id(user)
    if (
        pid is not None
        and VolunteerWorkHelper.objects.for_user(user).filter(record=record, person_id=pid).exists()
    ):
        return record
    raise Http404


def of_call(call) -> dict | None:
    record = VolunteerWorkRecord.objects.filter(call=call).first()
    if record is None:
        return None
    return {
        "record": record,
        "helpers": _helpers_of([record]).get(record.pk, []),
        "photos": vol.photos_of(record),
    }


def _may_file(actor, *, shift, call) -> bool:
    if call is None:
        return vol.runs(actor, shift.activity)
    return volunteer_calls.may_record(actor, call, volunteer_calls.coming(call))


def _store(record, prepared, *, actor, stored: list) -> None:
    from documents import attachments
    from documents.services import DocumentError

    for made in prepared:
        for label in ("full", "thumb"):
            file = SimpleUploadedFile(f"photo-{label}.jpg", made[label], content_type="image/jpeg")
            try:
                stored.append(
                    attachments.attach(record, file, actor=actor, label=label, allowed={"jpg"})
                )
            except DocumentError as exc:
                raise VolunteerError(str(exc)) from exc


def file_record(
    *,
    shift=None,
    call=None,
    helper_ids=(),
    include_me=False,
    done_on=None,
    minutes=None,
    note="",
    photos=(),
    actor,
    request=None,
) -> VolunteerWorkRecord:
    """Record what was done on one shift or one call, once."""
    if (shift is None) == (call is None):
        raise ValueError("one shift or one call")
    policy.require(actor, "volunteer.view")
    vol._refuse_read_only(actor)
    note = vol._text(note, vol.DONE_NOTE_MAX, "the note", one_line=False)
    if minutes is not None and not 0 <= int(minutes) <= 24 * 60:
        raise VolunteerError("Time spent: up to 24 hours.")
    photos = [p for p in photos if p]
    if len(photos) > vol.MAX_PHOTOS:
        raise VolunteerError(f"Up to {vol.MAX_PHOTOS} photos.")
    # A cheap check before the photo work (scan, re-encode); repeated under the lock.
    if not _may_file(actor, shift=shift, call=call):
        raise PermissionDenied("volunteer.work_record")
    prepared = [vol._photo(p) for p in photos]
    stored: list = []  # files written before a failure are removed again
    try:
        with transaction.atomic():
            transaction.on_commit(stored.clear)
            if shift is not None:
                shift = volunteer_shifts._locked(shift)
                activity = shift.activity
            else:
                call = volunteer_calls._locked(call)
                activity = call.activity
            if not _may_file(actor, shift=shift, call=call):
                raise PermissionDenied("volunteer.work_record")
            today = timezone.localdate()
            if shift is not None:
                volunteer_shifts._refuse_if_over(shift, "it can't be recorded again")
                if volunteer_shifts.starts_at(shift) > timezone.now():
                    raise VolunteerError("Record a shift once it has started.")
                done_on = shift.day
                allowed = {p.person_id for p in volunteer_shifts.people_on(shift)}
            else:
                if call.state != CallState.OPEN:
                    raise VolunteerError("This request is closed.")
                if done_on is None or done_on > today:
                    raise VolunteerError("Choose the day it was done (not a future day).")
                if done_on < timezone.localdate(call.created_at):
                    raise VolunteerError("That day is before the request.")
                due = {a.person_id for a in volunteer_calls.coming(call)}
                allowed = set(due)
                if vol.runs(actor, activity):  # also who came without answering
                    allowed |= {p.pk for p in volunteer_calls.helpers(activity)}
            helped = {int(i) for i in helper_ids} & allowed
            me = vol.person_id(actor)
            if include_me and me is not None:
                helped.add(me)
            if not helped:
                raise VolunteerError("Check who helped.")
            if activity.photo_required and not photos:
                raise VolunteerError("Add at least one photo of the finished job.")
            record = VolunteerWorkRecord.objects.create(
                activity=activity,
                shift=shift,
                call=call,
                done_on=done_on,
                minutes=minutes,
                note=note,
                filed_by=actor,
            )
            for person_id in sorted(helped):
                VolunteerWorkHelper.objects.create(record=record, person_id=person_id)
            if call is not None:
                volunteer_calls.close(call, CallState.DONE, actor)
                others = sorted(due - helped)
                if others and call.needed_on >= today:
                    transaction.on_commit(lambda: volunteer_calls.tell_done_early(call, others))
            _store(record, prepared, actor=actor, stored=stored)
            record_event(
                "volunteer.work_recorded",
                actor=actor,
                request=request,
                target=record,
                metadata={
                    "activity_id": activity.pk,
                    "record_id": record.pk,
                    "shift_id": shift.pk if shift else 0,
                    "call_id": call.pk if call else 0,
                    "helpers": len(helped),
                    "photos": len(prepared),
                },
            )
            if not vol.runs(actor, activity):
                transaction.on_commit(lambda: _tell_runners_recorded(record))
    except BaseException:
        for attachment in stored:
            try:
                attachment.file.storage.delete(attachment.file.name)
            except Exception:  # cleanup only; the error that matters is re-raised
                logger.warning("volunteer.photo_cleanup_failed")
        raise
    return record


def _tell_runners_recorded(record) -> None:
    left = " and left a note" if record.note else ""
    vol._send(
        vol.runner_emails(record.activity),
        f"Done: {record.activity.title}",
        f"A helper recorded what was done{left}. Sign in to see it.",
        vol.link("volunteer_manage", record.activity_id),
    )
