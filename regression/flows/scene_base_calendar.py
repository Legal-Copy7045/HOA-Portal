"""Scene for the base calendar flow (base_calendar.flow.js, 0.98.0): nothing to set but the
year and two of its lines. The plan comes from the demo's timing rules, so the flow picks the
next fiscal year's first new meeting (the budget meeting when the demo has no regular
meetings set) and the proposed budget to owners; every step
(reading, confirming, finding the reminder) goes through the pages.

Repeatable on the same data (catch-up #260): confirmed lines are kept for good (append-only),
so a second setup, for the walk's one retry of a failed flow, picks lines not confirmed yet:
the next new meeting and publication of the same year, else of the current fiscal year."""

from __future__ import annotations


def setup(scene) -> dict:
    from governance import opcal

    for year in reversed(opcal.choosable_years()):
        picked = _lines(opcal.plan(year))
        if picked is not None:
            meeting, publication = picked
            return {
                "year": year,
                "meeting_key": meeting.key,
                "meeting_title": meeting.title,
                "publication_key": publication.key,
                "publication_title": publication.title,
            }
    raise RuntimeError("no fiscal year has a new meeting and a publication left to confirm")


def _lines(plan):
    """The first meeting not on the calendar yet and the first publication still open (a new
    one before one already on Tasks and deadlines), or None when either is used up."""
    meeting = next((ln for ln in plan.meetings if ln.selectable and ln.status == "new"), None)
    open_pubs = [ln for ln in plan.others if ln.selectable and ln.kind == "publication"]
    open_pubs.sort(key=lambda ln: ln.status != "new")
    if meeting is None or not open_pubs:
        return None
    return meeting, open_pubs[0]
