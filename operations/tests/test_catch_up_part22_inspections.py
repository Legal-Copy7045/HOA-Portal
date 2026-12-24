"""Catch-up part 22 for Inspections and upkeep (#315, #316, #321): a draft keeps the checklist and
places it was begun with, what is filed names what was inspected, reminders and alerts reach each
person once and are tried again, and the records package covers whole rounds.
Fictional data only."""

from __future__ import annotations

import datetime
import re
from unittest import mock

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from community.models import CommonArea
from operations import inspection_pdf, rain_watch
from operations import inspections as svc
from operations.inspection_models import (
    Finding,
    FindingState,
    Inspection,
    InspectionPlan,
    InspectionReminderMark,
    InspectionState,
    RainReading,
    Reason,
)
from operations.tests.test_inspections import _answer_all, _photo, w  # noqa: F401

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]

FIXED_DAY = datetime.date(2027, 2, 20)  # nine days before the Mar 1 round
DAY = datetime.timedelta(days=1)


def _change_plan(plan, actor, **changes):
    fields = {
        "title": plan.title,
        "kind": plan.kind,
        "citation": plan.citation,
        "schedule": plan.schedule,
        "dates_text": ", ".join(svc.date_words(d) for d in plan.dates),
        "every_months": plan.every_months,
        "starts_on": plan.starts_on,
        "remind_days": plan.remind_days,
        "rain_hundredths": plan.rain_hundredths,
        "rain_days": plan.rain_days,
        "checklist_text": svc.checklist_text(plan.checklist),
        "committee": plan.committee,
        "assignee": plan.assignee,
        **changes,
    }
    return svc.save_plan(actor=actor, plan=plan, **fields)


def _filed_problem(w, *, urgent=False, reason=Reason.SCHEDULED):  # noqa: F811
    inspection = svc.start_inspection(w["plan"], actor=w["board"], reason=reason)
    key = w["plan"].checklist[2]["key"]
    _answer_all(inspection, w["board"], problem_key=key, urgent=urgent)
    svc.add_photo(inspection, actor=w["board"], uploaded=_photo(), item_key=key)
    inspection.refresh_from_db()
    return svc.file_inspection(inspection, actor=w["board"])


# --- What was begun is what is filed ----------------------------------------------------------


def test_a_problem_saved_before_the_plan_changed_still_becomes_a_finding(w):  # noqa: F811
    plan, board = w["plan"], w["board"]
    inspection = svc.start_inspection(plan, actor=board)
    key, words = plan.checklist[2]["key"], plan.checklist[2]["text"]
    _answer_all(inspection, board, problem_key=key)
    svc.add_photo(inspection, actor=board, uploaded=_photo(), item_key=key)
    other = CommonArea.objects.create(name="Entrance pond (demo)", kind="stormwater")
    _change_plan(plan, board, checklist_text="Fence | Standing", places=[other])
    inspection = Inspection.objects.get(pk=inspection.pk)
    assert svc.what_is_missing(inspection) == []
    filed = svc.file_inspection(inspection, actor=board)
    finding = Finding.objects.get(inspection=filed)
    assert finding.item_text == words
    assert filed.record.places == ["Stormwater basin (demo)"]
    assert "Fence" not in [i["text"] for i in filed.record.checklist]
    # The work order is for the place inspected, not where the plan points now.
    assert svc.finding_to_work_order(finding, actor=board).common_area == w["basin"]


def test_a_draft_the_rain_watch_opened_follows_the_plan_until_someone_begins(w):  # noqa: F811
    draft = Inspection.objects.create(
        plan=w["plan"], reason=Reason.STORM, storm_on=FIXED_DAY, round_due=FIXED_DAY + DAY * 2
    )
    plan = _change_plan(w["plan"], w["board"], checklist_text="Riser | Clear")
    assert [i["text"] for i in svc.checklist_of(Inspection.objects.get(pk=draft.pk))] == ["Riser"]
    svc.save_answers(draft, actor=w["board"], answers={plan.checklist[0]["key"]: {"result": "ok"}})
    _change_plan(plan, w["board"], checklist_text="Fence")
    draft = Inspection.objects.get(pk=draft.pk)
    assert [i["text"] for i in svc.checklist_of(draft)] == ["Riser"]


def test_a_work_order_names_every_place_when_there_are_several_or_one_was_renamed(w):  # noqa: F811
    CommonArea.objects.filter(pk=w["basin"].pk).update(name="North basin (demo)")
    w["plan"].refresh_from_db()
    filed = _filed_problem(w)
    CommonArea.objects.filter(pk=w["basin"].pk).update(name="Renamed basin (demo)")
    wo = svc.finding_to_work_order(filed.findings.get(), actor=w["board"])
    assert wo.common_area is None and "Inspected: North basin (demo)." in wo.description


def _page_form(client, url) -> dict:
    """The checklist form as a browser would send it back, unchanged."""
    page = client.get(url).content.decode()
    form = page.split('data-testid="answers-form"', 1)[1].split("</form>", 1)[0]
    out = dict(re.findall(r'<input type="hidden" name="(s_\w+)" value="([\w-]+)"', form))
    out |= dict(re.findall(r'name="(r_\w+|rating)" value="(\w+)" checked', form))
    out |= dict(re.findall(r'<textarea [^>]*name="(\w+)"[^>]*>([^<]*)</textarea>', form))
    out |= dict.fromkeys(re.findall(r'name="(u_\w+)" value="1" checked', form), "1")
    out |= dict(re.findall(r'name="(weather)" maxlength="120" value="([^"]*)"', form))
    return out | {"action": "save"}


def test_a_page_opened_earlier_never_undoes_what_was_saved_since(client, w):  # noqa: F811
    """Stand-in review SIR-001/501: two volunteers split one checklist on their phones."""
    inspection = svc.start_inspection(w["plan"], actor=w["board"])
    one, two = (i["key"] for i in w["plan"].checklist[:2])
    client.force_login(w["board"])
    url = reverse("inspection_detail", args=[inspection.pk])
    first, second = _page_form(client, url), _page_form(client, url)
    assert f"s_{one}" in first and "s_summary" in first
    first |= {f"r_{one}": "problem", f"n_{one}": "Silt", f"u_{one}": "1", "summary": "Wet"}
    client.post(url, first)
    client.post(url, second | {f"r_{two}": "ok", "weather": "Rain"})
    inspection.refresh_from_db()
    assert inspection.answers == {
        one: {"result": "problem", "note": "Silt", "urgent": True},
        two: {"result": "ok", "note": "", "urgent": False},
    }
    assert (inspection.summary, inspection.weather) == ("Wet", "Rain")
    # The older page adds a note to the same item: the result chosen since stays.
    client.post(url, second | {f"n_{one}": "Silt and a branch"})
    inspection.refresh_from_db()
    assert inspection.answers[one] == {
        "result": "problem",
        "note": "Silt and a branch",
        "urgent": True,
    }
    # It picks another result than the one chosen since: that one stays, and the page says so.
    said = client.post(url, second | {f"r_{one}": "ok", f"n_{two}": "Dry"}, follow=True)
    assert "their result was kept: " + w["plan"].checklist[0]["text"] in said.content.decode()
    inspection.refresh_from_db()
    assert inspection.answers[one]["result"] == "problem" and inspection.answers[one]["urgent"]
    assert inspection.answers[two]["note"] == "Dry"
    # Both wrote a note: both are kept.
    client.post(url, second | {f"n_{two}": "Mud"})
    inspection.refresh_from_db()
    assert inspection.answers[two] == {"result": "ok", "note": "Dry\nMud", "urgent": False}
    # A fresh page can still take the urgent mark and the summary away.
    page = _page_form(client, url) | {"summary": ""}
    del page[f"u_{one}"]
    client.post(url, page)
    inspection.refresh_from_db()
    assert inspection.answers[one]["urgent"] is False and inspection.summary == ""


def test_two_pages_that_changed_the_same_visit_lose_nothing(client, w):  # noqa: F811
    """Stand-in review round 3: the visit's own fields, long notes and an urgent mark."""
    inspection = svc.start_inspection(w["plan"], actor=w["board"])
    one = w["plan"].checklist[0]["key"]
    client.force_login(w["board"])
    url = reverse("inspection_detail", args=[inspection.pk])
    second = _page_form(client, url)
    texts = {"weather": "Rain", "summary": "Wet", f"n_{one}": "a" * 1500}
    client.post(url, second | texts | {"rating": "poor", f"r_{one}": "problem"})
    third = _page_form(client, url)
    client.post(url, third | {f"u_{one}": "1"})
    photos = {f"p_{one}": [_photo() for _ in range(13)]}
    texts = {"weather": "Sun", "summary": "Gate stuck", f"n_{one}": "b" * 1500}
    said = client.post(url, second | texts | {"rating": "good"} | photos, follow=True)
    page = said.content.decode()
    assert "their result was kept: Weather; Overall result" in page and "photos at a time" in page
    inspection.refresh_from_db()
    assert (inspection.weather, inspection.rating) == ("Rain", "poor")
    assert inspection.summary == "Wet\nGate stuck"
    assert inspection.answers[one]["note"] == "a" * 1500 + "\n" + "b" * 1500
    # The mark was put on the problem after the third page was opened: both stay.
    said = client.post(url, third | {f"r_{one}": "ok"}, follow=True)
    inspection.refresh_from_db()
    assert inspection.answers[one]["result"] == "problem" and inspection.answers[one]["urgent"]
    assert "their result was kept" in said.content.decode()


def test_a_long_joined_text_can_be_edited_whole(client, w):  # noqa: F811
    """0.177.0 review: the page let nobody save it before 1,000 characters were deleted."""
    one = w["plan"].checklist[0]["key"]
    inspection = svc.start_inspection(w["plan"], actor=w["board"])
    client.force_login(w["board"])
    url = reverse("inspection_detail", args=[inspection.pk])
    assert client.get(url).content.decode().count('maxlength="10000"') == 0
    joined = "a" * 1900 + "\n" + "b" * 1900
    Inspection.objects.filter(pk=inspection.pk).update(
        summary=joined, answers={one: {"result": "problem", "note": joined, "urgent": False}}
    )
    assert client.get(url).content.decode().count('maxlength="10000"') == 2
    form = _page_form(client, url)
    client.post(url, form | {"summary": joined + "!", f"n_{one}": joined + "?"})
    inspection.refresh_from_db()
    assert inspection.summary == joined + "!" and inspection.answers[one]["note"] == joined + "?"


def test_answers_to_an_item_that_left_the_checklist_are_said(client, w):  # noqa: F811
    """0.177.0 review: a rain-watch inspection follows its plan until someone begins it."""
    plan, board = w["plan"], w["board"]
    draft = Inspection.objects.create(
        plan=plan, reason=Reason.STORM, storm_on=FIXED_DAY, round_due=FIXED_DAY
    )
    client.force_login(board)
    url = reverse("inspection_detail", args=[draft.pk])
    form = _page_form(client, url)
    first = plan.checklist[0]
    _change_plan(
        plan,
        board,
        checklist_text=svc.checklist_text(
            [{**first, "text": "Inlet and forebay"}, *plan.checklist[1:]]
        ),
    )
    typed = {f"r_{first['key']}": "problem", f"n_{first['key']}": "Silt to the pipe"}
    page = client.post(url, form | typed, follow=True).content.decode()
    assert "1 answer was not saved" in page and "Silt to the pipe" in page
    assert "Look at the new checklist, then save or file." in page  # never filed without it
    # Nothing typed for it: nothing to say.
    assert "not saved" not in client.post(url, form, follow=True).content.decode()


def test_drafts_begun_before_the_upgrade_keep_their_checklist(w):  # noqa: F811
    from importlib import import_module

    from django.apps import apps

    begun = svc.start_inspection(w["plan"], actor=w["board"])
    waiting = Inspection.objects.create(
        plan=w["plan"], reason=Reason.STORM, storm_on=FIXED_DAY, round_due=FIXED_DAY
    )
    Inspection.objects.update(checklist=None, places=None)
    import_module("operations.migrations.0036_inspection_as_begun").keep_begun(apps, None)
    begun.refresh_from_db()
    waiting.refresh_from_db()
    assert begun.checklist == w["plan"].checklist
    assert begun.places == ["Stormwater basin (demo)"]
    assert waiting.checklist is None


def test_a_note_cleared_before_a_result_is_chosen_stays_cleared(client, w):  # noqa: F811
    inspection = svc.start_inspection(w["plan"], actor=w["board"])
    key = w["plan"].checklist[0]["key"]
    client.force_login(w["board"])
    url = reverse("inspection_detail", args=[inspection.pk])
    client.post(url, _page_form(client, url) | {f"n_{key}": "Silt at the pipe"})
    inspection.refresh_from_db()
    assert inspection.answers[key]["note"] == "Silt at the pipe"
    client.post(url, _page_form(client, url) | {f"n_{key}": ""})
    inspection.refresh_from_db()
    assert inspection.answers[key]["note"] == ""
    assert set(inspection.answers) == {key}  # items never touched keep no empty answer


# --- After filing ----------------------------------------------------------------------------


def test_a_retired_plans_filed_inspection_still_takes_notes_and_reports(client, w):  # noqa: F811
    from django.core.files.uploadedfile import SimpleUploadedFile

    filed = _filed_problem(w)
    svc.set_plan_active(w["plan"], False, actor=w["board"])
    client.force_login(w["volunteer"])
    url = reverse("inspection_detail", args=[filed.pk])
    page = client.get(url).content.decode()
    assert "Add the note" in page and 'name="report"' in page
    client.post(reverse("inspection_note", args=[filed.pk]), {"text": "Cleared by hand."})
    assert filed.notes.get().text == "Cleared by hand."
    filed.refresh_from_db()
    report = SimpleUploadedFile("engineer.pdf", b"%PDF-1.4\n%%EOF\n", "application/pdf")
    svc.add_report(filed, actor=w["volunteer"], uploaded=report)
    assert svc.reports_of(filed).count() == 1
    # Nobody else gained a way in: another committee's member still sees none of it.
    client.force_login(w["garden_member"])
    assert client.post(reverse("inspection_note", args=[filed.pk]), {"text": "x"}).status_code in (
        403,
        404,
    )
    with pytest.raises(svc.InspectionError):  # and a retired plan starts nothing new
        svc.start_inspection(w["other_plan"], actor=w["board"], reason="never")


def test_a_report_is_refused_on_a_draft_discarded_meanwhile(w):  # noqa: F811
    from django.core.files.uploadedfile import SimpleUploadedFile

    seen = svc.start_inspection(w["plan"], actor=w["board"])
    svc.discard_inspection(seen, actor=w["board2"])
    assert seen.state == InspectionState.DRAFT  # as the other tab still has it
    with pytest.raises(svc.InspectionError, match="discarded"):
        svc.add_report(
            seen,
            actor=w["board"],
            uploaded=SimpleUploadedFile("a.pdf", b"%PDF-1.4\n%%EOF\n", "application/pdf"),
        )


def test_a_finding_offers_only_what_can_be_done(client, w):  # noqa: F811
    filed = _filed_problem(w)
    url = reverse("inspection_detail", args=[filed.pk])
    client.force_login(w["board"])
    assert "Close without a work order" in client.get(url).content.decode()
    wo = svc.finding_to_work_order(filed.findings.get(), actor=w["board"])
    link = reverse("work_order_detail", args=[wo.pk])
    page = client.get(url).content.decode()
    assert "Close without a work order" not in page and link in page
    # A facilities committee member can't open work orders: the number, not a dead link.
    client.force_login(w["volunteer"])
    for name in (url, reverse("inspections")):
        page = client.get(name).content.decode()
        assert f"WO-{wo.pk}" in page and link not in page


def test_my_committees_offers_inspections_only_while_the_feature_is_on(client, w):  # noqa: F811
    from core.models import FeatureSetting

    client.force_login(w["volunteer"])
    assert "Inspections to record" in client.get(reverse("my_committees")).content.decode()
    FeatureSetting.objects.create(key="inspections", enabled=False)
    page = client.get(reverse("my_committees")).content.decode()
    assert "Facilities" in page and "Inspections to record" not in page


def test_an_open_finding_stays_on_my_items_after_the_last_plan_is_retired(w):  # noqa: F811
    _filed_problem(w)
    for plan in InspectionPlan.objects.all():
        svc.set_plan_active(plan, False, actor=w["board"])
    items = svc.my_items(w["board"])
    assert [i.title for i in items if "Finding" in i.title]
    assert svc.my_items(w["owner"]) == []


def test_owners_see_each_places_own_last_inspection(w):  # noqa: F811
    _filed_problem(w)
    pond = CommonArea.objects.create(name="Entrance pond (demo)", kind="stormwater")
    _change_plan(w["plan"], w["board"], places=[w["basin"], pond])
    rows = {r["places"]: r for r in svc.owner_status()}
    assert rows["Stormwater basin (demo)"]["last"] == FIXED_DAY
    assert rows["Stormwater basin (demo)"]["fixing"] == 1
    assert rows["Entrance pond (demo)"]["last"] is None
    assert rows["Entrance pond (demo)"]["fixing"] == 0


def test_the_owners_cost_is_said_under_the_section_the_board_recorded(client, w):  # noqa: F811
    from community import services as community
    from community.models import Lot

    filed = _filed_problem(w)
    client.force_login(w["board"])
    url = reverse("inspection_detail", args=[filed.pk])
    assert "An owner caused it (Declaration § 3.3)" in client.get(url).content.decode()
    community.set_rule(
        key="inspection.owner_cost_source", value="Declaration § 9.1", actor=w["board"]
    )
    assert "An owner caused it (Declaration § 9.1)" in client.get(url).content.decode()
    lot = Lot.objects.unscoped("test").first()
    violation = svc.finding_to_violation(filed.findings.get(), lot=lot, actor=w["board"])
    assert "Under Declaration § 9.1 the owner pays" in violation.description
    assert "§ 3.3" not in violation.description


def test_a_long_note_never_costs_the_words_that_say_who_pays(w):  # noqa: F811
    from community.models import Lot

    finding = _filed_problem(w).findings.get()
    Finding.objects.filter(pk=finding.pk).update(note="x" * 3990)
    lot = Lot.objects.unscoped("test").first()
    violation = svc.finding_to_violation(finding, lot=lot, actor=w["board"])
    assert len(violation.description) == 4000
    assert violation.description.endswith("obstruction of the stormwater facilities.")


# --- Dates -----------------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["Mar ²", "Mar ①", "Mar x"])
def test_a_day_that_is_no_number_is_refused_in_words(text):
    with pytest.raises(svc.InspectionError, match="not a date"):
        svc.parse_dates(text)


@pytest.mark.parametrize("months", [18, 36, 60])
def test_a_plan_due_less_than_once_a_year_shows_its_missed_round(w, months):  # noqa: F811
    plan = svc.save_plan(
        actor=w["board"],
        title="Outlet survey",
        schedule="months",
        every_months=months,
        starts_on=FIXED_DAY - DAY * 400,
        checklist_text="Outlet",
    )
    assert svc.next_round(plan, FIXED_DAY) == FIXED_DAY - DAY * 400
    inspection = svc.start_inspection(plan, actor=w["board"])
    _answer_all(inspection, w["board"])
    svc.file_inspection(Inspection.objects.get(pk=inspection.pk), actor=w["board"])
    assert svc.next_round(plan, FIXED_DAY) == svc._add_months(plan.starts_on, months)


# --- Reminders and alerts --------------------------------------------------------------------


def _failing(monkeypatch, *addresses):
    """The email service refuses these addresses."""
    from comms import notify

    real = notify.send_mail

    def send(subject, body, sender, to, **kwargs):
        if to[0] in addresses:
            return 0
        return real(subject, body, sender, to, **kwargs)

    monkeypatch.setattr(notify, "send_mail", send)


def _to():
    return sorted(m.to[0] for m in mail.outbox)


def test_a_reminder_that_failed_reaches_only_who_missed_it(w, monkeypatch):  # noqa: F811
    svc.set_plan_active(w["other_plan"], False, actor=w["board"])
    due = datetime.date(2027, 3, 1)
    board, board2 = w["board"].email, w["board2"].email
    with monkeypatch.context() as m:
        _failing(m, board2)
        assert svc.send_reminders(due) == 1
    assert _to() == [board]
    mail.outbox.clear()
    assert svc.send_reminders(due + DAY) == 1  # the next day's run
    assert _to() == [board2]
    mail.outbox.clear()
    assert svc.send_reminders(due + DAY) == 0 and svc.send_reminders(due + DAY * 2) == 0
    assert svc.send_reminders(due + DAY * 7) == 2  # overdue: weekly


def test_a_reminder_missed_long_ago_is_not_sent_out_of_the_blue(w):  # noqa: F811
    svc.set_plan_active(w["other_plan"], False, actor=w["board"])
    opens = datetime.date(2027, 3, 1) - DAY * w["plan"].remind_days
    assert svc.send_reminders(opens + DAY * (svc.REMINDER_TRIES_DAYS + 1)) == 0
    assert svc.send_reminders(opens + DAY * svc.REMINDER_TRIES_DAYS) == 2


def test_an_urgent_problem_whose_email_failed_is_told_again(
    w,  # noqa: F811
    monkeypatch,
    django_capture_on_commit_callbacks,
):
    board, board2 = w["board"].email, w["board2"].email
    with monkeypatch.context() as m, django_capture_on_commit_callbacks(execute=True):
        _failing(m, board2)
        filed = _filed_problem(w, urgent=True)
    first = [m for m in mail.outbox if m.subject.endswith("found a problem")]
    assert [m.to[0] for m in first] == [board]
    assert "at Stormwater basin (demo), filed today" in first[0].body
    mail.outbox.clear()
    now = timezone.now()
    assert svc.send_owed_alerts(now) == 0  # its own email may still be going out
    assert svc.send_owed_alerts(now + datetime.timedelta(hours=1)) == 1
    assert _to() == [board2]
    assert svc.send_owed_alerts(now + datetime.timedelta(hours=2)) == 0
    assert InspectionReminderMark.objects.filter(reason=f"urgent:{filed.pk}", kind="done").exists()


def test_an_after_storm_alert_is_tried_again_only_while_it_waits(w, monkeypatch):  # noqa: F811
    later = timezone.now() + datetime.timedelta(hours=1)
    assert rain_watch._open_storm(w["plan"], FIXED_DAY - DAY, 150, "40.70,-79.80")  # never told
    assert svc.send_owed_alerts(later) == 2 and "Heavy rain" in mail.outbox[0].subject
    assert svc.send_owed_alerts(later) == 0
    assert rain_watch._open_storm(w["plan"], FIXED_DAY, 150, "40.70,-79.80")
    draft = Inspection.objects.get(storm_on=FIXED_DAY)
    svc.discard_inspection(draft, actor=w["board"])
    assert svc.send_owed_alerts(later) == 0
    assert rain_watch._open_storm(w["plan"], FIXED_DAY - DAY * 2, 150, "40.70,-79.80")
    svc.set_plan_active(w["plan"], False, actor=w["board"])
    assert svc.send_owed_alerts(later) == 0  # nobody could file it


def test_someone_mailed_at_their_own_address_or_held_back_is_not_mailed_again(w, monkeypatch):  # noqa: F811
    from comms import mailhold, notify

    board, person = w["board"], w["board2"].person
    person.email = "Other.Address@example.com"
    person.save()
    mark = {"plan": w["plan"], "reason": "rain:1", "due_on": FIXED_DAY, "sent_on": FIXED_DAY}
    send = {"subject": "Heavy rain", "body": "x", "urgent": True}
    with monkeypatch.context() as m:
        _failing(m, "gone@example.com")
        to = [person.email, "gone@example.com"]
        assert svc._mail_each(mark, to, **send) == 1
        assert svc._mail_each(mark, to, **send) == 0
        # A copy the message hold keeps is dealt with; it is not kept again on every run.
        held = mark | {"reason": "rain:2"}
        m.setattr(notify, "mail_board", mock.Mock(return_value=0))
        m.setattr(mailhold, "active", lambda: True)
        m.setattr(mailhold, "address_allowed", lambda address: False)
        assert svc._mail_each(held, [board.email], **send) == 0
        assert svc._mail_each(held, [board.email], **send) == 0
        assert notify.mail_board.call_count == 1


def test_a_storm_draft_gets_the_days_later_total(w, monkeypatch):  # noqa: F811
    from community import services as community
    from core import weather
    from core.policy import SYSTEM

    community.set_rule(key="weather.location", value="40.70, -79.80", actor=SYSTEM)
    monkeypatch.setattr(weather, "configured", lambda: True)
    amounts = {FIXED_DAY: 120}
    monkeypatch.setattr(rain_watch, "rain_by_day", lambda *a, **k: dict(amounts))
    assert rain_watch.check(FIXED_DAY) == 1
    amounts[FIXED_DAY] = 260
    assert rain_watch.check(FIXED_DAY) == 0
    draft = Inspection.objects.get(reason=Reason.STORM)
    assert draft.rain_hundredths == 260 == RainReading.objects.get(day=FIXED_DAY).hundredths
    amounts[FIXED_DAY] = 200  # a later, smaller read never lowers it
    rain_watch.check(FIXED_DAY)
    draft.refresh_from_db()
    assert draft.rain_hundredths == 260


# --- The records package ---------------------------------------------------------------------


def _package(client, start, end):
    return client.get(
        reverse("inspection_records"),
        {"make": "pdf", "start": start.isoformat(), "end": end.isoformat()},
    )


def test_the_records_package_covers_five_years_at_most(client, w):  # noqa: F811
    client.force_login(w["board"])
    start = datetime.date(2024, 1, 1)
    ok = _package(client, start, datetime.date(2029, 1, 1))
    assert ok["Content-Type"] == "application/pdf"
    refused = client.get(
        reverse("inspection_records"),
        {"make": "pdf", "start": "1900-01-01", "end": "2027-02-20"},
        follow=True,
    )
    assert "Choose a period of 5 years at most." in refused.content.decode()
    typo = {"make": "pdf", "start": "9996-01-01", "end": "9997-01-01"}
    refused = client.get(reverse("inspection_records"), typo, follow=True)
    assert "Check the years of the two dates." in refused.content.decode()


def test_a_round_done_early_counts_and_a_long_reason_is_printed_whole(w, monkeypatch):  # noqa: F811
    from core import pdf

    printed = {}
    real = pdf.render

    def render(paras, **kwargs):
        printed["text"] = "\n".join(str(p[1]) for p in paras)
        return real(paras, **kwargs)

    monkeypatch.setattr(pdf, "render", render)
    filed = _filed_problem(w)  # on Feb 20, for the round due Mar 1
    reason = " ".join(["The board looked at the riser and it drains."] * 20) + " THE END."
    svc.close_finding(filed.findings.get(), actor=w["board"], note=reason)
    assert filed.findings.get().state == FindingState.CLOSED
    inspection_pdf.records_pdf(
        [w["plan"]], datetime.date(2027, 3, 1), datetime.date(2027, 3, 31), actor=w["board"]
    )
    row = next(x for x in printed["text"].splitlines() if "Mar 1, 2027" in x and "Fair" in x)
    assert "Feb 20" in row and "Not d" not in row
    inspection_pdf.records_pdf(
        [w["plan"]], datetime.date(2027, 2, 1), datetime.date(2027, 2, 28), actor=w["board"]
    )
    assert f"Why it was closed: {reason}" in printed["text"]
    assert "Feb 20, 2027  Outlet" in printed["text"]  # the day is whole too


# --- The rest --------------------------------------------------------------------------------


def test_a_masked_copy_keeps_every_checklist_item():
    from core.maskcopy import _json_scrub

    items = [{"key": f"k{n}", "text": words} for n, words in enumerate(["Riser", "Fence", "Inlet"])]
    texts = [i["text"] for i in _json_scrub(items)]
    assert len(set(texts)) == 3 and not {"Riser", "Fence", "Inlet"} & set(texts)
    assert [i["text"] for i in svc.parse_checklist("\n".join(texts))] == texts


def test_the_inspections_settings_are_asked_only_with_the_feature_on():
    from community import setup
    from community.rules import REGISTRY
    from core.models import FeatureSetting

    spec = REGISTRY["inspection.owner_cost_source"]
    assert setup.rule_active(spec)
    FeatureSetting.objects.create(key="inspections", enabled=False)
    assert not setup.rule_active(spec)
    assert setup.rule_active(REGISTRY["weather.dashboard"])  # the dashboard's own card
