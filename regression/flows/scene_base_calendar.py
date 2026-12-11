"""Scene for the base calendar flow (base_calendar.flow.js, 0.98.0): nothing to set but the
year and two of its lines. The plan comes from the demo's timing rules, so the flow picks the
next fiscal year's first new meeting (the budget meeting when the demo has no regular
meetings set) and the proposed budget to owners; every step
(reading, confirming, finding the reminder) goes through the pages."""

from __future__ import annotations


def setup(scene) -> dict:
    from governance import opcal

    year = opcal.choosable_years()[-1]
    plan = opcal.plan(year)
    meeting = next(ln for ln in plan.meetings if ln.selectable and ln.status == "new")
    publication = next(ln for ln in plan.others if ln.selectable and ln.kind == "publication")
    return {
        "year": year,
        "meeting_key": meeting.key,
        "meeting_title": meeting.title,
        "publication_key": publication.key,
        "publication_title": publication.title,
    }
