"""Catch-up 0.179.6, operations: inspections (#574), the rain watch (#333) and volunteers (#309).
Fictional data only."""

from __future__ import annotations

import datetime
import importlib

import pytest
from django.apps import apps
from django.urls import reverse
from django.utils import timezone

from community.models import CommonArea
from core import locks, weather
from operations import inspections as svc
from operations import rain_watch, tasks
from operations import volunteering as vol
from operations.inspection_models import Inspection, InspectionReminderMark, Reason
from operations.tests.test_catch_up_part22_inspections import (
    DAY,
    FIXED_DAY,
    _change_plan,
    _filed_problem,
)
from operations.tests.test_catch_up_part22_inspections import w as w
from operations.tests.test_volunteering import (
    _feature_on,  # noqa: F401
    activity,  # noqa: F401
    board,  # noqa: F401
    chair,  # noqa: F401
    grounds,  # noqa: F401
    neighbor,  # noqa: F401
    owner,  # noqa: F401
)

pytestmark = pytest.mark.django_db

HERE, THERE = "40.70,-79.80", "41.00,-80.10"


def test_a_renamed_place_keeps_its_inspections_beside_one_with_its_old_name(w):
    _filed_problem(w)
    name = w["basin"].name
    twin = CommonArea.objects.create(name=name, kind="stormwater")
    _change_plan(w["plan"], w["board"], places=[w["basin"], twin])
    w["basin"].name = "North basin (demo)"
    w["basin"].save()
    rows = [r for r in svc.owner_status() if "North basin (demo)" in r["places"]]
    assert rows and rows[0]["last"] == timezone.localdate()


def test_a_place_renamed_before_never_takes_the_inspections_of_its_old_names_next_owner(w):
    """Its old name went to another place, which was inspected after the change."""
    basin, name = w["basin"], w["basin"].name
    basin.name = "Old basin (demo)"
    basin.save()
    twin = CommonArea.objects.create(name=name, kind="stormwater")
    _change_plan(w["plan"], w["board"], places=[twin])
    _filed_problem(w)
    _change_plan(w["plan"], w["board"], places=[basin, twin])
    by_place = {p: r for r in svc.owner_status() for p in r["places"].split(", ")}
    assert by_place[name]["last"] and not by_place["Old basin (demo)"]["last"]


def test_a_new_place_never_shows_inspections_from_before_it_was_there(w):
    """0.179.6 rebuilt review, SIR-703: it took a renamed place's old name."""
    basin, name = w["basin"], w["basin"].name
    _filed_problem(w)
    basin.name = "Old basin (demo)"
    basin.save()
    twin = CommonArea.objects.create(name=name, kind="stormwater")
    _change_plan(w["plan"], w["board"], places=[basin, twin])
    by_place = {p: r for r in svc.owner_status() for p in r["places"].split(", ")}
    assert by_place["Old basin (demo)"]["last"] and not by_place[name]["last"]
    twin.name = "Second basin (demo)"  # now nothing has the inspected name
    twin.save()
    by_place = {p: r for r in svc.owner_status() for p in r["places"].split(", ")}
    assert by_place["Old basin (demo)"]["last"] and not by_place[twin.name]["last"]


def test_a_draft_takes_the_later_rain_only_of_its_own_place(w):
    assert rain_watch._open_storm(w["plan"], FIXED_DAY, 150, HERE)
    draft = Inspection.objects.get(reason=Reason.STORM)
    rain_watch._refresh_drafts(FIXED_DAY, 300, THERE)
    draft.refresh_from_db()
    assert draft.rain_hundredths == 150
    rain_watch._refresh_drafts(FIXED_DAY, 200, HERE)
    draft.refresh_from_db()
    assert draft.rain_hundredths == 200


def test_an_owed_alert_another_job_is_sending_is_left_to_it(w, monkeypatch):
    later = timezone.now() + datetime.timedelta(hours=1)
    assert rain_watch._open_storm(w["plan"], FIXED_DAY - DAY, 150, HERE)
    mark = InspectionReminderMark.objects.get(kind=InspectionReminderMark.DUE)
    real, asked = locks.held_alone, []

    class Taken:
        def __enter__(self):
            return False

        def __exit__(self, *exc):
            return False

    with monkeypatch.context() as m:
        m.setattr(locks, "held_alone", lambda model, key: asked.append((model, key)) or Taken())
        assert svc.send_owed_alerts(later) == 0
    assert asked == [(InspectionReminderMark, mark.pk)] and locks.held_alone is real
    assert svc.send_owed_alerts(later) == 2


def test_the_update_keeps_the_checklist_of_a_draft_with_only_a_summary_or_rating(w):
    kinds = ({"summary": "Looked fine"}, {"rating": "good"}, {})
    drafts = [
        Inspection.objects.create(
            plan=w["plan"],
            reason=Reason.STORM,
            storm_on=FIXED_DAY - DAY * n,
            round_due=FIXED_DAY,
            **kept,
        )
        for n, kept in enumerate(kinds)
    ]
    importlib.import_module("operations.migrations.0042_catch_up_0179_6").keep_begun(apps, None)
    for draft in drafts:
        draft.refresh_from_db()
    assert [d.checklist == w["plan"].checklist for d in drafts] == [True, True, False]
    assert drafts[0].places == [w["basin"].name] and drafts[2].places is None


@pytest.mark.parametrize("refused", [True, False])
def test_the_rain_watch_fails_only_when_someone_must_act(monkeypatch, refused):
    """#333 SIR-051: a refused key or used-up reads show on System status as a failed job."""
    error = weather.WeatherRefused("no") if refused else weather.WeatherError("away")

    def check():
        raise error

    monkeypatch.setattr(rain_watch, "check", check)
    if refused:
        with pytest.raises(weather.WeatherRefused):
            tasks.rain_watch(0)
    else:
        assert tasks.rain_watch(0) == 0


def test_terms_signed_on_a_page_without_their_version_are_refused(client, owner, chair):  # noqa: F811
    client.force_login(owner)
    sent = {"typed_name": "Pat Example", "adult": "1", "agree": "1"}
    client.post(reverse("volunteer_terms"), sent)
    assert vol.accepted(owner) is None
    client.post(reverse("volunteer_terms"), {**sent, "version": vol.current_terms().version})
    assert vol.accepted(owner) is not None
