"""A resale certificate's own history (D-RESALE-HISTORY, owner 2026-12-13):
its workflow steps, each certificate issued (the first and every
correction), and every time it was emailed, sent by mail, mailed or
downloaded: who, when and which certificate.

Read from the request's workflow events and the audit log's events about
the request (ids and counts only, never addresses or network details). The
request was fetched through the reader's scoped queryset. Who sees what:
people who prepare certificates and the auditor (``lot.view_all``, not on
their own home's certificate, D65) see everything; anyone else who can open
the request sees the steps, the certificates, the sends and mailings, and
their own downloads, never who else downloaded it.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from core import conflicts, policy
from core.scoping import system_access

# Audit actions shown on the history (with ``document.sent`` for this kind).
ACTIONS = (
    "resale.certificate_downloaded",
    "resale.certificate_mailed",
    "document.sent",
)
MAIL_CLASSES = {
    "first_class": "first class",
    "certified": "certified",
    "certified_receipt": "certified, return receipt",
}


@dataclass
class Entry:
    at: datetime.datetime
    what: str
    detail: str = ""
    who: object = None  # a User (shown with {% actor_label %}), None: automatic
    note: str = ""
    kind: str = "step"  # step, issued, emailed, mailed, downloaded


def _certificate(number, obj) -> str:
    if obj.payoff_only:
        return "the payoff page"
    return f"certificate {number}" if number else "the certificate"


def history(obj, user) -> list[Entry]:
    """Newest first."""
    from audit.models import AuditEvent
    from core.models import WorkflowEvent
    from core.templatetags.portal import state_label, step_label
    from ledger import services

    staff = policy.can(user, "lot.view_all") and not conflicts.is_own(user, obj)
    out: list[Entry] = []
    for e in WorkflowEvent.objects.filter(workflow="resale", object_id=str(obj.pk)).select_related(
        "actor"
    ):
        out.append(
            Entry(
                e.created_at,
                services.PAYOFF_ISSUE["label"]
                if obj.payoff_only and e.action == "issue"
                else step_label(e),
                f"Now {state_label(e.to_state).lower()}",
                who=e.actor,
                note=e.note,
            )
        )
    revisions = services.certificate_revisions(obj)
    first_issued = revisions[0].issued_at if revisions else None
    for r in revisions:
        what = (
            "Payoff page issued"
            if obj.payoff_only
            else "Certificate 1 issued"
            if r.number == 1
            else f"Corrected certificate {r.number} issued"
        )
        detail = f"Signed by {r.issuer_name}" if r.issuer_name else ""
        if r.number > 1:
            detail += f"{'; ' if detail else ''}replaces certificate {r.number - 1}"
        out.append(Entry(r.issued_at, what, detail, who=r.issued_by, kind="issued"))
    with system_access("resale certificate history: events about a request already in scope"):
        events = list(
            AuditEvent.objects.filter(
                target_type=obj._meta.label_lower,
                target_id=str(obj.pk),
                action__in=ACTIONS,
                outcome="success",
            ).select_related("actor")
        )
    for e in events:
        m = e.metadata or {}
        number = m.get("revision")
        if e.action == "resale.certificate_downloaded":
            if not staff and getattr(e.actor, "pk", None) != getattr(user, "pk", None):
                continue
            # Before 0.107.0 a download did not say whether it was a draft:
            # one before the first issue was.
            before_issue = first_issued is None or e.occurred_at < first_issued
            preview = m.get("preview", before_issue)
            if not preview:
                what = f"Downloaded {_certificate(number, obj)}"
            elif before_issue:
                what = "Draft downloaded (before issue)"
            else:
                what = "Draft of a corrected certificate downloaded"
            out.append(Entry(e.occurred_at, what, who=e.actor, kind="downloaded"))
        elif e.action == "document.sent":
            if m.get("kind") != "resale_certificate":
                continue
            if m.get("channel") == "email":
                n = int(m.get("emailed") or 0)
                detail = f"To {n} {'person' if n == 1 else 'people'}"
                if m.get("email_failed"):
                    detail += f"; {m['email_failed']} could not be sent"
                out.append(
                    Entry(
                        e.occurred_at,
                        f"Emailed {_certificate(number, obj)}",
                        detail,
                        who=e.actor,
                        kind="emailed",
                    )
                )
            else:
                n = int(m.get("letters") or 0)
                how = MAIL_CLASSES.get(m.get("mail_class") or "", "")
                detail = f"{n} letter{'s' if n != 1 else ''}" + (f", {how}" if how else "")
                out.append(
                    Entry(
                        e.occurred_at,
                        f"Sent {_certificate(number, obj)} by mail",
                        detail,
                        who=e.actor,
                        kind="mailed",
                    )
                )
        elif e.action == "resale.certificate_mailed":
            n = int(m.get("homes") or 0)
            out.append(
                Entry(
                    e.occurred_at,
                    f"Mailed {_certificate(number, obj)}",
                    "Recorded as mailed in Paper mail"
                    + (f" ({n} home{'s' if n != 1 else ''})" if n else ""),
                    who=e.actor,
                    kind="mailed",
                )
            )
    out.sort(key=lambda x: x.at, reverse=True)
    return out
