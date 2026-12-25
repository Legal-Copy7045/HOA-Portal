"""What to change outside the portal when an office changes hands (D-HANDOVER).

A reminder, not an approval: the list shows on the new officer's page for
SHOWN_DAYS after their start date, with links, and goes away by itself.
"""

from __future__ import annotations

import datetime

from django.urls import reverse
from django.utils import timezone

from community.models import Office
from core import policy

SHOWN_DAYS = 60  # Form 8822-B is due within 60 days of the change

_ALL = frozenset(Office.values)
_MONEY = frozenset({Office.PRESIDENT, Office.TREASURER})
_RECORDS = frozenset({Office.PRESIDENT, Office.SECRETARY})

# (offices, what to do, why or when, link label, link address or page name,
#  the permission that opens the page)
_STEPS = (
    (
        _MONEY,
        "Tell the IRS if its contact person changed: Form 8822-B",
        "Due within 60 days, when the person who left was the one named to the IRS "
        "(the responsible party).",
        "Form 8822-B (IRS)",
        "https://www.irs.gov/forms-pubs/about-form-8822-b",
        "",
    ),
    (
        _MONEY,
        "Change the signers at the bank, then record it here",
        "Ask the bank first. The person who left comes off the account.",
        "Bank signers",
        "bank_signers",
        "signers.view",
    ),
    (
        _MONEY,
        "Change the contact person at the card processor",
        "Sign in to the card processor's own website and put the new officer in place of the "
        "one who left.",
        "",
        "",
        "",
    ),
    (
        _ALL,
        "Name the new officer on the state's next annual report",
        "Filed with the PA Department of State by June 30 each year.",
        "File the annual report (PA Department of State)",
        "https://file.dos.pa.gov/",
        "",
    ),
    (
        _ALL,
        "Hand over the outside logins",
        "Email, bank, insurance, website and utility accounts: add the new officer and take off "
        "the one who left.",
        "",
        "",
        "",
    ),
    (
        _RECORDS,
        "Print a fresh emergency sheet",
        "It names who to call. Replace the old copies.",
        "Emergency sheet",
        "emergency_sheet",
        "system.view_tasks",
    ),
)


def steps(office: str, viewer) -> list[dict]:
    """The reminders for one office. A page the viewer can't open is named
    without a link."""
    out = []
    for offices, what, why, label, target, permission in _STEPS:
        if office not in offices:
            continue
        url = target
        if target and not target.startswith("https://"):
            url = reverse(target) if policy.can(viewer, permission) else ""
        if target == "emergency_sheet" and not policy.can(viewer, "system.run_task"):
            what = "Ask a system administrator to print a fresh emergency sheet"
        out.append(
            {
                "what": what,
                "why": why,
                "label": label if url else "",
                "url": url,
                "outside": url.startswith("https://"),
            }
        )
    return out


def lists_for(holdings, viewer, today: datetime.date | None = None) -> list[dict]:
    """The list for each office that started in the last SHOWN_DAYS (or is
    about to start) and has not ended; none for a further term."""
    today = today or timezone.localdate()

    def again(h) -> bool:  # the same person goes on in the same office
        return any(
            o.office == h.office
            and o.start_date < h.start_date
            and (o.end_date is None or o.end_date >= h.start_date - datetime.timedelta(days=1))
            for o in holdings
        )

    return [
        {"office": h.get_office_display(), "steps": steps(h.office, viewer)}
        for h in holdings
        if (h.end_date is None or h.end_date > today)
        and h.start_date >= today - datetime.timedelta(days=SHOWN_DAYS)
        and not again(h)
    ]
