"""Incident response records (D108; the procedure is docs/incident-response.md).

A board member or sysadmin declares an incident (title, kind, severity,
summary); everyone working it adds timeline entries (notes, actions taken,
containment steps, notices sent, severity changes); it is closed with a
post-incident review (cause, what was learned, follow-ups) and the breach
assessment the procedure asks for (73 P.S. § 2301 et seq., with counsel).
Every record is append-only (model, trigger, grants) and audited with ids
and codes only; the board and the sysadmins are emailed when an incident is
declared, when its severity changes and when it is closed. The incident
timeline on System status (D74) gets a line for each.

Typed words are operations words: the forms say not to type names,
addresses, account numbers or keys. They are shown only to the board,
sysadmins and the auditor (``incident.view``).
"""

from __future__ import annotations

from django.conf import settings
from django.db import IntegrityError, transaction
from django.urls import reverse

from audit import actions as audit_actions
from audit.services import record_event
from core import policy
from core.models import (
    BreachAssessment,
    Incident,
    IncidentClosure,
    IncidentEntry,
    IncidentEntryKind,
    IncidentKind,
    IncidentSeverity,
)

for _name, _text, _fields in [
    ("incident.declared", "Incident declared", ("incident_id", "kind", "severity")),
    ("incident.entry_added", "Incident timeline entry added", ("incident_id", "entry_kind")),
    ("incident.severity_changed", "Incident severity changed", ("incident_id", "severity")),
    ("incident.closed", "Incident closed with its review", ("incident_id", "breach_assessment")),
]:
    audit_actions.register(audit_actions.ActionSpec(_name, _text, frozenset(_fields)))

VIEW = "incident.view"
MANAGE = "incident.manage"


class IncidentError(ValueError):
    pass


def _clean(text: str, limit: int) -> str:
    return (text or "").strip()[:limit]


def current_severity(incident: Incident) -> str:
    changes = [e.severity for e in incident.entries.all() if e.severity]
    return changes[-1] if changes else incident.severity


def is_open(incident: Incident) -> bool:
    return not IncidentClosure.objects.filter(incident=incident).exists()


def _recipients() -> list[str]:
    from community.services import board_emails
    from core.health import sysadmin_emails

    return sorted(set(board_emails()) | set(sysadmin_emails()))


def _notify(incident: Incident, what: str) -> None:
    """Board and sysadmins, through the board notification path; the email
    carries the severity and a link, never the typed words."""
    from comms.notify import mail_board

    severity = IncidentSeverity(current_severity(incident)).label
    body = (
        f"Incident #{incident.pk} {what}.\n"
        f"Kind: {IncidentKind(incident.kind).label}. {severity}.\n\n"
        "Follow the incident response procedure (docs/incident-response.md); details, "
        "the timeline and the next steps are in the portal:\n"
        f"{settings.PORTAL_BASE_URL}{reverse('incident_detail', args=[incident.pk])}\n\n"
        f"-- \n{settings.SITE_NAME}"
    )
    emails = _recipients()
    transaction.on_commit(
        lambda: mail_board(
            emails, subject=f"Incident #{incident.pk} {what}", body=body, urgent=True
        )
    )


def _timeline(incident: Incident, words: str, state: str) -> None:
    from core import ops_timeline
    from core.models import OpsEventKind

    ops_timeline.record(
        OpsEventKind.HOST if incident.kind != IncidentKind.OPERATIONAL else OpsEventKind.HEALTH,
        f"Incident #{incident.pk} {words}",
        key="incident",
        state=state,
    )


def declare(*, title: str, kind: str, severity: str, summary: str, actor, request=None):
    policy.require(actor, MANAGE)
    title, summary = _clean(title, 120), _clean(summary, 2000)
    if not title or not summary:
        raise IncidentError("Give a short title and say what was noticed.")
    if kind not in IncidentKind.values:
        raise IncidentError("Choose the kind of incident.")
    if severity not in IncidentSeverity.values:
        raise IncidentError("Choose a severity.")
    with transaction.atomic():
        incident = Incident.objects.create(
            title=title, kind=kind, severity=severity, summary=summary, declared_by=actor
        )
        record_event(
            "incident.declared",
            actor=actor,
            request=request,
            target=incident,
            metadata={"incident_id": incident.pk, "kind": kind, "severity": severity},
        )
        _notify(incident, "declared")
    _timeline(incident, f"declared ({IncidentSeverity(severity).label})", "problem")
    return incident


def add_entry(incident: Incident, *, kind: str, text: str, severity: str = "", actor, request=None):
    policy.require(actor, MANAGE)
    if not is_open(incident):
        raise IncidentError("This incident is closed: declare a new one if it came back.")
    text = _clean(text, 2000)
    if kind not in IncidentEntryKind.values:
        raise IncidentError("Choose what kind of entry this is.")
    if kind == IncidentEntryKind.SEVERITY:
        if severity not in IncidentSeverity.values:
            raise IncidentError("Choose the new severity.")
        if severity == current_severity(incident):
            raise IncidentError("That is already the severity.")
    else:
        severity = ""
    if not text:
        raise IncidentError("Say what happened or what was done.")
    with transaction.atomic():
        entry = IncidentEntry.objects.create(
            incident=incident, kind=kind, text=text, severity=severity, author=actor
        )
        record_event(
            "incident.entry_added",
            actor=actor,
            request=request,
            target=incident,
            metadata={"incident_id": incident.pk, "entry_kind": kind},
        )
        if severity:
            record_event(
                "incident.severity_changed",
                actor=actor,
                request=request,
                target=incident,
                metadata={"incident_id": incident.pk, "severity": severity},
            )
            _notify(incident, f"changed to {IncidentSeverity(severity).label}")
    if severity:
        _timeline(incident, f"now {IncidentSeverity(severity).label}", "info")
    return entry


def close(
    incident: Incident,
    *,
    breach_assessment: str,
    cause: str,
    review: str,
    follow_ups: str = "",
    actor,
    request=None,
):
    """Close with the post-incident review. A privacy incident cannot be
    closed as "no personal information" without saying so explicitly; every
    closure needs the cause and the review."""
    policy.require(actor, MANAGE)
    cause, review, follow_ups = _clean(cause, 2000), _clean(review, 4000), _clean(follow_ups, 2000)
    if breach_assessment not in BreachAssessment.values:
        raise IncidentError("Record the breach assessment (see the procedure, section 7).")
    if not cause or not review:
        raise IncidentError("The review needs the cause and what was learned.")
    try:
        with transaction.atomic():
            closure = IncidentClosure.objects.create(
                incident=incident,
                breach_assessment=breach_assessment,
                cause=cause,
                review=review,
                follow_ups=follow_ups,
                closed_by=actor,
            )
            record_event(
                "incident.closed",
                actor=actor,
                request=request,
                target=incident,
                metadata={"incident_id": incident.pk, "breach_assessment": breach_assessment},
            )
            _notify(incident, "closed")
    except IntegrityError as exc:
        raise IncidentError("This incident is already closed.") from exc
    _timeline(incident, "closed with its review", "recovered")
    return closure


def visible(user):
    policy.require(user, VIEW)
    return Incident.objects.select_related("declared_by").prefetch_related("entries")


def open_incidents(user) -> list[Incident]:
    if not policy.can(user, VIEW):
        return []
    return list(Incident.objects.filter(closure__isnull=True).order_by("-declared_at"))


def my_items(user) -> list:
    """Each open incident on My items of whoever may work it."""
    from django.utils import timezone

    from core.my_items import Item

    if not policy.can(user, MANAGE):
        return []
    out = []
    for incident in open_incidents(user):
        severity = current_severity(incident)
        out.append(
            Item(
                "Incidents",
                f"Open incident: {incident.title}",
                f"{IncidentSeverity(severity).label}; close it with its review when it is over",
                reverse("incident_detail", args=[incident.pk]),
                "danger" if severity in ("sev1", "sev2") else "warning",
                timezone.localdate(incident.declared_at),
                nav="sysadmin_activity",
                icon="alert",
            )
        )
    return out
