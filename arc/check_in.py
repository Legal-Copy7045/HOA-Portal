"""The portal checks a home change request in (D-ARC-CHECK-IN, owner 2026-12-24). Off
until the board turns it on (``operations.standing``).

A submitted request that has everything (``missing`` finds nothing) starts its review by
itself, as "Complete: start review" does by hand. The committee sees every file and scan
before it decides, and may still ask for changes.

A person still looks at a request with something missing, one somebody returned as
incomplete or sent back before, one made from a paper or an email, one of the type "Other", and one
with a scanned form nobody has checked. Neighbor acknowledgments read from a scan have
their own switch (rule ``arc.signoff_auto_confirm``).
"""

from __future__ import annotations

from django.db import transaction
from django.urls import reverse

from arc import permits, services
from arc.models import (
    ArcRequest,
    ArcState,
    ScanReading,
    SignoffProposal,
    SignoffRequest,
    SignoffState,
)
from core.models import WorkflowEvent
from core.policy import SYSTEM
from core.scoping import system_access
from core.workflow import WorkflowError
from operations import standing, standing_acts
from operations.standing_specs import ARC_CHECK_IN

OTHER = "Other"  # arc migration 0006: says nothing about what is planned


def _files(req) -> tuple[list, list]:
    """(the plans and photos, every file still on the request)."""
    from arc.signoff_views import SIGNED_FORM_LABELS
    from documents.attachments import attachments_for

    gone = services.removed_file_ids(req)
    files = [a for a in attachments_for(req) if a.pk not in gone]
    plans = [
        a
        for a in files
        if a.label not in SIGNED_FORM_LABELS and not a.label.startswith(services.PERMIT_LABEL)
    ]
    return plans, files


def _unchecked_scan(req) -> bool:
    """A reading still to come, or one with an answer nobody confirmed. One that failed
    has nothing to check: while its neighbor's answer is missing, that holds the request."""
    from arc.paper import waiting_requests

    gone = services.removed_file_ids(req)
    return (
        ScanReading.objects.filter(arc_request=req)
        .exclude(state__in=("done", "failed"))
        .exclude(attachment_id__in=gone)
        .exists()
        or SignoffProposal.objects.filter(reading__arc_request=req, state="pending")
        .exclude(reading__attachment_id__in=gone)
        .exists()
        or req.pk in waiting_requests()
    )


def _by_a_person(req) -> str:
    """Why a person looks at it whatever it holds, or ""."""
    from comms.inbox_ui import made_from_email
    from documents.add_document import made

    if made_from_email("arc", req.pk):
        return "it was made from an email"
    if made("arc.arcrequest", req.pk):
        return "it was made from a paper"
    if WorkflowEvent.objects.filter(
        workflow="arc", object_id=str(req.pk), action__in=("return_incomplete", "send_back")
    ).exists():
        return "it was sent back before"
    return ""


def missing(req) -> list[str]:
    """What a submitted request still lacks, in plain words; empty when it has everything."""
    with system_access("arc check-in: what a request holds"):
        out = [w for w in (_by_a_person(req),) if w]
        kinds = {t.name for t in services.active_project_types()}
        names = req.type_names
        if not names or any(n not in kinds for n in names):
            out.append("its type of project isn't on the list")
        if OTHER in names:
            out.append("its type is Other, so a person looks at it")
        for value, words in (
            (req.description, "what is planned"),
            (req.location_codes, "where on the property"),
            (req.materials, "the materials"),
            (req.planned_start, "the planned start"),
        ):
            if not value:
                out.append(f"{words} isn't filled in")
        rules, sizes = services.permit_rules(), req.project_sizes or {}
        for name in names:
            kind = rules.get(name)
            if kind and kind.permit_rule == permits.ABOVE_SIZE and not sizes.get(name):
                out.append(f"the size of the {name.lower()} isn't given")
        plans, files = _files(req)
        if not plans:
            out.append("there is no plan, drawing or photo")
        if any(not services._scan_passed(a) for a in files):
            out.append("a file hasn't passed the safety scan")
        if _unchecked_scan(req):
            out.append("a scanned form waits for a person to check it")
        if SignoffRequest.objects.filter(arc_request=req, state=SignoffState.PENDING).exists():
            out.append("a neighbor hasn't answered yet")
        if not req.affected_lots.exists():  # their owners don't review it
            out.append("no neighboring home is recorded")
    return out


def on() -> standing.State | None:
    return standing.shown(ARC_CHECK_IN)


def words(req) -> str:
    """For My items: why this one waits for a person, once the portal checks requests in."""
    if on() is None:
        return ""
    found = missing(req)
    return f"Not started by the portal: {'; '.join(found)}. " if found else ""


def run() -> int:
    """Start the review of each request that has everything; how many."""
    st = standing.in_force(ARC_CHECK_IN)
    if st is None:
        return 0
    done = 0
    with system_access("arc check-in: submitted requests"):
        for req in ArcRequest.objects.filter(state=ArcState.SUBMITTED).order_by("pk"):
            if missing(req):
                continue
            try:
                with transaction.atomic():
                    # Again under the row's lock: a file or an answer may have come meanwhile.
                    locked = ArcRequest.objects.select_for_update().get(pk=req.pk)
                    if locked.state != ArcState.SUBMITTED or missing(locked):
                        continue
                    if not standing_acts.record(st, f"arc:{req.pk}"):
                        continue  # started once and sent back since: a person's now
                    services.ARC.apply(
                        locked, "accept", actor=SYSTEM, note="Has everything: started by the portal"
                    )
            except WorkflowError:
                continue
            done += 1
    return done


def recent() -> list[tuple]:
    return [
        (
            a.at,
            f"Started the review of request #{a.key.split(':')[1]}",
            reverse("arc_detail", args=[a.key.split(":")[1]]),
        )
        for a in standing_acts.rows(ARC_CHECK_IN)
    ]
