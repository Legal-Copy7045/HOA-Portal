"""Inspections and upkeep (D-INSPECT, owner 2026-12-18).

Plans with a schedule and a checklist; each inspection's answers and photos
(location and camera details dropped); filing freezes an append-only record
and turns problems into findings; a finding becomes a work order whose
completion fixes it; one PDF of the records for the township. Who: board and
manager record and set up plans, the auditor reads, a facilities committee
member records only their own committee's plans, owners see none of it.
Fictional data only.
"""

from __future__ import annotations

import datetime
import io

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, transaction
from django.urls import reverse

from audit.models import AuditEvent
from community.models import CommonArea, Role
from community.tests.factories import LotFactory, make_member
from core import policy
from core.policy import SYSTEM
from governance import committee_settings as cs
from governance import services as gov
from governance.models import CommitteeKind
from operations import inspections as svc
from operations import services as ops
from operations.inspection_models import (
    Finding,
    FindingState,
    Inspection,
    InspectionNote,
    InspectionPhoto,
    InspectionPlan,
    InspectionRecord,
    InspectionState,
    Reason,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]

FIXED_DAY = datetime.date(2027, 2, 20)  # nine days before the Mar 1 round


def _jpeg_with_location() -> bytes:
    from PIL import Image

    exif = Image.Exif()
    exif[0x010F] = "FictionalCam"
    exif[0x8825] = {1: "N", 2: (40.0, 45.0, 0.0), 3: "W", 4: (75.0, 10.0, 0.0)}
    out = io.BytesIO()
    Image.new("RGB", (900, 600), (60, 110, 70)).save(out, "JPEG", exif=exif)
    return out.getvalue()


def _photo(name="basin.jpg") -> SimpleUploadedFile:
    return SimpleUploadedFile(name, _jpeg_with_location(), content_type="image/jpeg")


@pytest.fixture
def w():
    board = make_member(board=True)
    board2 = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    auditor = make_member(roles=[Role.AUDITOR])
    owner = make_member(lots=[LotFactory(street_address="4 Heron Lane")])
    volunteer = make_member(lots=[LotFactory(street_address="6 Heron Lane")])
    garden_member = make_member(lots=[LotFactory(street_address="8 Heron Lane")])
    facilities = gov.create_committee(name="Facilities", actor=board)
    cs.update_settings(facilities, kind=CommitteeKind.FACILITIES, actor=board)
    gov.appoint_committee_member(facilities, person=volunteer.person, actor=board)
    garden = gov.create_committee(name="Garden", actor=board)
    gov.appoint_committee_member(garden, person=garden_member.person, actor=board)
    basin = CommonArea.objects.create(name="Stormwater basin (demo)", kind="stormwater")
    template = dict(svc.TEMPLATES["stormwater"])
    template.pop("rain_hundredths")
    stormwater = svc.save_plan(
        actor=board,
        rain_hundredths=100,
        committee=facilities,
        places=[basin],
        **template,
    )
    sweeping = svc.save_plan(actor=manager, **svc.TEMPLATES["sweeping"])
    return {
        "board": board,
        "board2": board2,
        "manager": manager,
        "auditor": auditor,
        "owner": owner,
        "volunteer": volunteer,
        "garden_member": garden_member,
        "facilities": facilities,
        "basin": basin,
        "plan": stormwater,
        "other_plan": sweeping,
    }


def _answer_all(inspection, actor, problem_key=None, urgent=False):
    answers = {}
    for item in inspection.plan.checklist:
        if item["key"] == problem_key:
            answers[item["key"]] = {
                "result": "problem",
                "note": "Outlet half blocked",
                "urgent": urgent,
            }
        else:
            answers[item["key"]] = {"result": "ok", "note": ""}
    return svc.save_answers(inspection, actor=actor, answers=answers, rating="fair")


# --- Schedules ------------------------------------------------------------------------------


def test_the_stormwater_template_follows_exhibit_c(w):
    plan = w["plan"]
    assert plan.dates == ["03-01", "06-01", "09-01", "12-01"]
    assert plan.rain_hundredths == 100
    assert svc.next_round(plan) == datetime.date(2027, 3, 1)
    assert svc.parse_dates("Mar 1, 06-01") == ["03-01", "06-01"]
    with pytest.raises(svc.InspectionError):
        svc.parse_dates("Feb 29")
    rounds = svc.year_rounds(plan, 2027)
    assert [r["when"] for r in rounds] == [
        datetime.date(2027, 3, 1),
        datetime.date(2027, 6, 1),
        datetime.date(2027, 9, 1),
        datetime.date(2027, 12, 1),
    ]


def test_only_a_facilities_committee_can_be_given_a_plan(w):
    garden = gov.create_committee(name="Trees", actor=w["board"])
    with pytest.raises(svc.InspectionError):
        svc.save_plan(actor=w["board"], plan=w["plan"], committee=garden, **svc.TEMPLATES["pipes"])


# --- Who may do what ------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["owner", "garden_member"])
def test_owners_and_other_committees_never_reach_inspections(client, w, who):
    client.force_login(w[who])
    assert client.get(reverse("inspection_plan", args=[w["plan"].pk])).status_code in (403, 404)
    inspection = svc.start_inspection(w["plan"], actor=w["board"])
    response = client.get(reverse("inspection_detail", args=[inspection.pk]))
    assert response.status_code in (403, 404)
    response = client.post(reverse("inspection_plan_action", args=[w["plan"].pk, "start"]))
    assert response.status_code in (403, 404)
    assert Inspection.objects.count() == 1
    if who == "owner":
        assert client.get(reverse("inspections")).status_code == 403
    else:  # a committee member of another kind sees an empty page
        page = client.get(reverse("inspections"))
        assert page.status_code == 200
        assert w["plan"].title.encode() not in page.content


def test_a_facilities_volunteer_records_only_their_committees_plans(client, w):
    vol = w["volunteer"]
    assert policy.can(vol, "inspection.record")
    assert not policy.can(vol, "inspection.menu")
    assert list(svc.plans_for(vol)) == [w["plan"]]
    client.force_login(vol)
    assert client.get(reverse("inspection_plan", args=[w["other_plan"].pk])).status_code == 404
    response = client.post(reverse("inspection_plan_action", args=[w["other_plan"].pk, "extra"]))
    assert response.status_code == 404
    response = client.post(reverse("inspection_plan_action", args=[w["plan"].pk, "start"]))
    inspection = Inspection.objects.get(plan=w["plan"])
    assert response["Location"] == reverse("inspection_detail", args=[inspection.pk])
    assert client.get(reverse("inspection_plan_new")).status_code == 403
    assert client.get(reverse("inspection_plan_edit", args=[w["plan"].pk])).status_code == 403
    # Their My committees page links the plans; their items count there.
    page = client.get(reverse("my_committees"))
    assert b'data-testid="facilities-inspections"' in page.content
    items = svc.my_items(vol)
    assert items and all(i.nav == "my_committees" for i in items)


def test_the_auditor_reads_but_never_records(client, w):
    client.force_login(w["auditor"])
    assert client.get(reverse("inspections")).status_code == 200
    assert client.get(reverse("inspection_plan", args=[w["plan"].pk])).status_code == 200
    response = client.post(reverse("inspection_plan_action", args=[w["plan"].pk, "start"]))
    assert response.status_code in (403, 404)
    with pytest.raises(PermissionDenied):
        svc.start_inspection(w["plan"], actor=w["auditor"])


def test_the_manager_records_but_only_the_board_closes_a_finding(w):
    inspection = svc.start_inspection(w["plan"], actor=w["manager"])
    key = w["plan"].checklist[2]["key"]
    _answer_all(inspection, w["manager"], problem_key=key)
    svc.add_photo(inspection, actor=w["manager"], uploaded=_photo(), item_key=key)
    svc.file_inspection(inspection, actor=w["manager"])
    finding = Finding.objects.get(inspection=inspection)
    with pytest.raises(PermissionDenied):
        svc.close_finding(finding, actor=w["manager"], note="Not ours")
    svc.close_finding(finding, actor=w["board"], note="Cleared on the day by the inspector")
    finding.refresh_from_db()
    assert finding.state == FindingState.CLOSED


# --- Recording and filing -------------------------------------------------------------------


def test_filing_needs_every_answer_a_note_and_a_photo_for_problems(w):
    board = w["board"]
    inspection = svc.start_inspection(w["plan"], actor=board)
    assert inspection.round_due == datetime.date(2027, 3, 1)
    # Starting again returns the same draft.
    assert svc.start_inspection(w["plan"], actor=board) == inspection
    with pytest.raises(svc.InspectionError, match="Answer every item"):
        svc.file_inspection(inspection, actor=board)
    key = w["plan"].checklist[1]["key"]
    _answer_all(inspection, board, problem_key=key)
    with pytest.raises(svc.InspectionError, match="photo"):
        svc.file_inspection(inspection, actor=board)
    svc.add_photo(inspection, actor=board, uploaded=_photo(), item_key=key)
    svc.file_inspection(inspection, actor=board)
    inspection.refresh_from_db()
    assert inspection.state == InspectionState.FILED
    record = InspectionRecord.objects.get(inspection=inspection)
    assert record.answers[key]["result"] == "problem"
    assert record.places == ["Stormwater basin (demo)"]
    assert Finding.objects.get(inspection=inspection).item_key == key
    # The round is answered; the next is June 1.
    assert svc.next_round(w["plan"]) == datetime.date(2027, 6, 1)
    # A filed inspection never changes.
    with pytest.raises(svc.InspectionError):
        _answer_all(inspection, board)
    with pytest.raises(svc.InspectionError):
        svc.add_photo(inspection, actor=board, uploaded=_photo(), item_key=key)
    assert AuditEvent.objects.filter(action="inspection.filed").count() == 1


def test_the_filed_record_and_its_notes_are_append_only(w):
    board = w["board"]
    inspection = svc.start_inspection(w["plan"], actor=board)
    _answer_all(inspection, board)
    svc.file_inspection(inspection, actor=board)
    record = InspectionRecord.objects.get(inspection=inspection)
    record.summary = "changed"
    with pytest.raises(Exception), transaction.atomic():  # noqa: B017 - model or trigger
        record.save()
    inspection.refresh_from_db()
    note = svc.add_note(inspection, actor=board, text="The township engineer visited too.")
    with pytest.raises(Exception), transaction.atomic(), connection.cursor() as cursor:  # noqa: B017
        cursor.execute("UPDATE operations_inspectionnote SET text = 'x' WHERE id = %s", [note.pk])
    assert InspectionNote.objects.get(pk=note.pk).text.startswith("The township")


def test_photos_lose_location_and_camera_details_and_stay_private(client, w):
    board = w["board"]
    inspection = svc.start_inspection(w["plan"], actor=board)
    key = w["plan"].checklist[0]["key"]
    client.force_login(board)
    response = client.post(
        reverse("inspection_detail", args=[inspection.pk]),
        {
            "action": "save",
            f"r_{key}": "problem",
            f"n_{key}": "Cracked headwall",
            f"p_{key}": _photo(),
        },
    )
    assert response.status_code == 302
    photo = InspectionPhoto.objects.get(inspection=inspection)
    assert photo.item_key == key
    url = reverse("inspection_photo", args=[inspection.pk, photo.pk])
    data = b"".join(client.get(url).streaming_content)
    assert data[:2] == b"\xff\xd8"
    assert b"Exif" not in data and b"FictionalCam" not in data
    inspection.refresh_from_db()
    assert inspection.answers[key]["note"] == "Cracked headwall"
    # An owner never gets the picture.
    client.force_login(w["owner"])
    assert client.get(url).status_code in (403, 404)


def test_a_photo_removed_from_a_draft_keeps_the_typed_answers(client, w):
    board = w["board"]
    inspection = svc.start_inspection(w["plan"], actor=board)
    key = w["plan"].checklist[0]["key"]
    photo = svc.add_photo(inspection, actor=board, uploaded=_photo(), item_key=key)
    client.force_login(board)
    client.post(
        reverse("inspection_photo_remove", args=[inspection.pk, photo.pk]),
        {f"r_{key}": "ok", f"n_{key}": "Fine after all"},
    )
    photo.refresh_from_db()
    inspection.refresh_from_db()
    assert photo.removed
    assert inspection.answers[key] == {"result": "ok", "note": "Fine after all", "urgent": False}


def test_a_storm_inspection_is_due_after_the_rain(client, w):
    board = w["board"]
    client.force_login(board)
    rained = FIXED_DAY - datetime.timedelta(days=1)
    client.post(
        reverse("inspection_plan_action", args=[w["plan"].pk, "storm"]),
        {"storm_on": rained.isoformat(), "rain": "1.4"},
    )
    storm = Inspection.objects.get(reason=Reason.STORM)
    assert storm.rain_hundredths == 140
    assert storm.round_due == rained + datetime.timedelta(days=2)
    # The same storm again opens the same inspection; a future day is refused.
    assert (
        svc.start_inspection(w["plan"], actor=board, reason=Reason.STORM, storm_on=rained) == storm
    )
    with pytest.raises(svc.InspectionError):
        svc.start_inspection(
            w["plan"], actor=board, reason=Reason.STORM, storm_on=FIXED_DAY + datetime.timedelta(1)
        )
    for bad in ("inf", "nan", "-1", "abc"):
        client.post(
            reverse("inspection_plan_action", args=[w["plan"].pk, "storm"]),
            {"storm_on": (rained - datetime.timedelta(days=2)).isoformat(), "rain": bad},
        )
    assert Inspection.objects.filter(reason=Reason.STORM).count() == 1


def test_a_report_can_be_added_after_filing(client, w):
    board = w["board"]
    inspection = svc.start_inspection(w["plan"], actor=board)
    _answer_all(inspection, board)
    svc.file_inspection(inspection, actor=board)
    client.force_login(board)
    pdf = SimpleUploadedFile("engineer.pdf", b"%PDF-1.4\n%%EOF\n", content_type="application/pdf")
    client.post(reverse("inspection_report", args=[inspection.pk]), {"report": pdf})
    report = svc.reports_of(inspection).get()
    url = reverse("inspection_report_file", args=[inspection.pk, report.pk])
    assert client.get(url).status_code == 200
    client.force_login(w["owner"])
    assert client.get(url).status_code in (403, 404)


# --- Findings and work orders ---------------------------------------------------------------


def test_a_findings_work_order_fixes_it_when_completed(client, w):
    board = w["board"]
    inspection = svc.start_inspection(w["plan"], actor=board)
    key = w["plan"].checklist[2]["key"]
    _answer_all(inspection, board, problem_key=key, urgent=True)
    svc.add_photo(inspection, actor=board, uploaded=_photo(), item_key=key)
    mail.outbox.clear()

    svc.file_inspection(inspection, actor=board)
    finding = Finding.objects.get(inspection=inspection)
    assert finding.urgent
    client.force_login(board)
    response = client.post(
        reverse("inspection_finding_action", args=[inspection.pk, finding.pk, "work_order"])
    )
    finding.refresh_from_db()
    wo = finding.work_order
    assert response["Location"] == reverse("work_order_detail", args=[wo.pk])
    assert wo.priority == "urgent" and wo.common_area == w["basin"]
    assert finding.state == FindingState.WORK_ORDER
    vendor = ops.save_vendor(name="Basin Care (demo)", actor=board)
    wo.vendor = vendor
    wo.save()
    ops.WORK_ORDER.apply(wo, "assign", actor=board)
    ops.WORK_ORDER.apply(wo, "complete", actor=board, note="Outlet cleared")
    finding.refresh_from_db()
    assert finding.state == FindingState.FIXED
    assert "WO-" in finding.resolution
    assert not svc.open_findings(board).exists()


def test_a_cancelled_work_order_opens_its_finding_again(w):
    board = w["board"]
    inspection = svc.start_inspection(w["plan"], actor=board)
    key = w["plan"].checklist[3]["key"]
    _answer_all(inspection, board, problem_key=key)
    svc.add_photo(inspection, actor=board, uploaded=_photo(), item_key=key)
    svc.file_inspection(inspection, actor=board)
    finding = Finding.objects.get(inspection=inspection)
    wo = svc.finding_to_work_order(finding, actor=board)
    ops.WORK_ORDER.apply(wo, "cancel", actor=board, note="Wrong vendor scope")
    finding.refresh_from_db()
    assert finding.state == FindingState.OPEN and finding.work_order == wo


def test_an_urgent_finding_emails_the_board_when_filed(w, django_capture_on_commit_callbacks):
    board = w["board"]
    inspection = svc.start_inspection(w["plan"], actor=board)
    key = w["plan"].checklist[1]["key"]
    _answer_all(inspection, board, problem_key=key, urgent=True)
    svc.add_photo(inspection, actor=board, uploaded=_photo(), item_key=key)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        svc.file_inspection(inspection, actor=board)
    assert mail.outbox, "the board hears about an urgent finding at once"
    body = mail.outbox[-1].body
    assert reverse("inspection_detail", args=[inspection.pk]) in body


# --- Reminders, My items, the records PDF ---------------------------------------------------


def test_reminders_go_once_when_the_round_enters_its_window(w):
    plan = w["plan"]
    plan.assignee = w["board"].person
    plan.save()
    start = datetime.date(2027, 3, 1) - datetime.timedelta(days=plan.remind_days)
    mail.outbox.clear()
    assert svc.send_reminders(on=start) >= 1
    assert svc.send_reminders(on=start) == 0  # never twice the same day
    assert svc.send_reminders(on=start + datetime.timedelta(days=1)) == 0
    subjects = [m.subject for m in mail.outbox]
    assert any("Stormwater" in s for s in subjects)


def test_reminders_never_go_to_someone_who_may_not_see_the_plan(client, w):
    """Aikido PR 236: an owner can't be named for a plan's reminders, and an
    assignee who loses the right stops getting them."""
    template = dict(svc.TEMPLATES["sweeping"])
    with pytest.raises(svc.InspectionError):
        svc.save_plan(actor=w["board"], assignee=w["owner"].person, **template)
    with pytest.raises(svc.InspectionError):  # a member of another committee's plan
        svc.save_plan(actor=w["board"], assignee=w["volunteer"].person, **template)
    ok = svc.save_plan(
        actor=w["board"],
        assignee=w["volunteer"].person,
        committee=w["facilities"],
        **template,
    )
    assert svc.reminder_email(ok) == w["volunteer"].person.email
    client.force_login(w["board"])
    import re

    page = client.get(reverse("inspection_plan_new")).content.decode()
    select = re.search(r'<select name="assignee".*?</select>', page, re.S).group(0)
    assert f'value="{w["owner"].person.pk}"' not in select
    assert f'value="{w["manager"].person.pk}"' in select
    plan = w["plan"]
    plan.assignee = w["owner"].person  # set some other way, e.g. before a role ended
    plan.save()
    assert svc.reminder_email(plan) == ""


def test_a_failed_reminder_is_tried_again_the_same_day(w):
    """Aikido PR 236: the day's claim is kept only once a mail went."""
    from unittest import mock

    start = datetime.date(2027, 3, 1) - datetime.timedelta(days=w["plan"].remind_days)
    mail.outbox.clear()
    with mock.patch("comms.notify.mail_board", return_value=0):
        assert svc.send_reminders(on=start) == 0
    assert svc.send_reminders(on=start) >= 1  # the next run sends it
    assert svc.send_reminders(on=start) == 0  # and then never twice


def test_a_plan_retired_meanwhile_opens_nothing(w):
    """Aikido PR 236: the start and the rain watch decide on the locked,
    current plan, never on an older copy."""
    from operations import rain_watch

    stale = InspectionPlan.objects.get(pk=w["plan"].pk)
    svc.set_plan_active(w["plan"], False, actor=w["board"])
    with pytest.raises(PermissionDenied):
        svc.start_inspection(stale, actor=w["board"])
    assert not rain_watch._open_storm(stale, datetime.date(2027, 2, 18), 300, "KXYZ")
    assert not Inspection.objects.filter(plan=w["plan"]).exists()


def test_a_reminder_that_errors_is_not_marked_sent(w):
    """Aikido PR 236 follow-up: nothing is claimed before the send succeeds."""
    from unittest import mock

    start = datetime.date(2027, 3, 1) - datetime.timedelta(days=w["plan"].remind_days)
    with (
        mock.patch("comms.notify.mail_board", side_effect=RuntimeError("mail down")),
        pytest.raises(RuntimeError),
    ):
        svc.send_reminders(on=start)
    assert svc.send_reminders(on=start) >= 1


def _digest(user, mode="daily"):
    from community.models import ContactProfile
    from core.scoping import system_access

    with system_access("test"):
        ContactProfile.objects.update_or_create(
            person=user.person, defaults={"board_email_mode": mode}
        )


def _held(user):
    from comms.models import BoardDigestItem
    from core.scoping import system_access

    with system_access("test"):
        return BoardDigestItem.objects.filter(user=user, area="Inspections").count()


def test_a_retried_reminder_never_holds_a_second_digest_entry(w):
    """Aikido PR 236 and catch-up #265: the hold is recorded in the database with
    the hold itself, so a retry (even after the cache is cleared) holds nothing twice."""
    from unittest import mock

    from django.core.cache import cache

    start = datetime.date(2027, 3, 1) - datetime.timedelta(days=w["plan"].remind_days)
    _digest(w["board"])
    with (
        mock.patch("comms.notify.mail_board", side_effect=RuntimeError("down")),
        pytest.raises(RuntimeError),
    ):
        svc.send_reminders(on=start)
    assert _held(w["board"]) == 1
    cache.clear()  # an eviction between the runs
    mail.outbox.clear()
    assert svc.send_reminders(on=start) >= 1
    assert _held(w["board"]) == 1
    assert w["board"].email not in [a for m in mail.outbox for a in m.to]
    cache.clear()
    assert svc.send_reminders(on=start) == 0  # the day is marked done for good


def test_a_failure_while_holding_holds_nothing(w):
    """Catch-up #265: the hold and its mark are one transaction, so a worker that
    stops between them leaves nothing held and the next run holds it once."""
    from unittest import mock

    start = datetime.date(2027, 3, 1) - datetime.timedelta(days=w["plan"].remind_days)
    _digest(w["board"])
    with (
        mock.patch.object(svc, "_mark", side_effect=RuntimeError("worker stopped")),
        pytest.raises(RuntimeError),
    ):
        svc.send_reminders(on=start)
    assert _held(w["board"]) == 0
    svc.send_reminders(on=start)
    assert _held(w["board"]) == 1


def test_a_member_who_moves_off_the_digest_before_the_retry_is_mailed(w):
    """Catch-up #265: a retry reads each member's delivery choice again."""
    from unittest import mock

    start = datetime.date(2027, 3, 1) - datetime.timedelta(days=w["plan"].remind_days)
    _digest(w["board"])
    with (
        mock.patch("comms.notify.mail_board", side_effect=RuntimeError("down")),
        pytest.raises(RuntimeError),
    ):
        svc.send_reminders(on=start)
    _digest(w["board"], "now")
    mail.outbox.clear()
    assert svc.send_reminders(on=start) >= 1
    assert w["board"].email in [a for m in mail.outbox for a in m.to]


def test_the_package_summary_comes_from_the_filed_records(client, w):
    """Aikido PR 236 follow-up: renaming a plan, moving its places or
    changing its citation never rewrites the summary of what was filed."""
    board = w["board"]
    plan = w["plan"]
    inspection = svc.start_inspection(plan, actor=board)
    _answer_all(inspection, board)
    svc.file_inspection(inspection, actor=board)
    old_title, old_cite = plan.title, plan.citation
    plan.title = "Renamed plan (demo)"
    plan.citation = "A different rule (demo)"
    plan.save()
    plan.places.set([CommonArea.objects.create(name="Other area (demo)", kind="other")])
    client.force_login(board)
    response = client.get(
        reverse("inspection_records"),
        {"make": "pdf", "start": "2027-01-01", "end": "2027-12-31"},
    )
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(response.content))
    text = " ".join(" ".join((p.extract_text() or "") for p in reader.pages).split())
    assert "Filed as: " + old_title in text
    required = text.split("Required by: ", 1)[1][:120]
    assert required.startswith(old_cite) and "A different rule" not in required
    assert "Places inspected: Stormwater basin (demo)" in text
    assert "Other area (demo)" not in text


def test_two_starts_of_one_round_share_one_draft_under_the_plans_lock(w):
    """Aikido PR 236: check and create run under the plan's row lock."""
    from unittest import mock

    with mock.patch.object(svc, "lock_plan", wraps=svc.lock_plan) as lock:
        first = svc.start_inspection(w["plan"], actor=w["board"])
        second = svc.start_inspection(w["plan"], actor=w["manager"])
        storm = svc.start_inspection(
            w["plan"],
            actor=w["board"],
            reason=Reason.STORM,
            storm_on=datetime.date(2027, 2, 18),
        )
        again = svc.start_inspection(
            w["plan"],
            actor=w["manager"],
            reason=Reason.STORM,
            storm_on=datetime.date(2027, 2, 18),
        )
    assert first.pk == second.pk and storm.pk == again.pk
    assert lock.call_count == 4
    assert Inspection.objects.filter(plan=w["plan"]).count() == 2


def test_my_items_lists_the_round_due_for_the_board(w):
    items = [i for i in svc.my_items(w["board"]) if i.area == "Inspections"]
    assert any(i.due == datetime.date(2027, 3, 1) and i.nav == "inspections" for i in items)
    assert svc.my_items(w["owner"]) == []


def test_the_records_pdf_lists_rounds_and_is_audited(client, w):
    board = w["board"]
    inspection = svc.start_inspection(w["plan"], actor=board)
    key = w["plan"].checklist[2]["key"]
    _answer_all(inspection, board, problem_key=key)
    svc.add_photo(inspection, actor=board, uploaded=_photo(), item_key=key)
    svc.file_inspection(inspection, actor=board)
    client.force_login(w["auditor"])
    assert client.get(reverse("inspection_records")).status_code == 200
    response = client.get(
        reverse("inspection_records"),
        {"make": "pdf", "start": "2027-01-01", "end": "2027-12-31", "photos": "1"},
    )
    assert response.status_code == 200
    assert response["Content-Type"] == "application/pdf"
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(response.content))
    text = "".join(page.extract_text() or "" for page in reader.pages)
    assert "Stormwater" in text
    assert len(reader.pages) >= 3  # summary, the checklist page, a photo page
    assert AuditEvent.objects.filter(action="inspection.records_made").count() == 1


def test_editing_the_plan_never_rewrites_the_filed_records(client, w):
    """Aikido PR 236: the township package reads the filed record, not the
    plan as it is now."""
    board = w["board"]
    plan = w["plan"]
    inspection = svc.start_inspection(plan, actor=board)
    first_item = plan.checklist[0]["text"]
    _answer_all(inspection, board)
    svc.file_inspection(inspection, actor=board)
    plan.kind = "maintenance"
    plan.checklist = [{"key": "new", "text": "Something else entirely"}]
    plan.schedule = "months"
    plan.every_months = 5
    plan.save()
    client.force_login(board)
    response = client.get(
        reverse("inspection_records"),
        {"make": "pdf", "start": "2027-01-01", "end": "2027-12-31"},
    )
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(response.content))
    text = " ".join((page.extract_text() or "") for page in reader.pages)
    text = " ".join(text.split())
    assert " ".join(first_item.split())[:30] in text
    assert "Something else entirely" not in text
    assert "Mar 1, 2027" in text  # the round it answered, though no longer scheduled


def test_the_overview_and_plan_pages_load_for_the_board(client, w):
    client.force_login(w["board"])
    page = client.get(reverse("inspections"))
    assert page.status_code == 200
    assert b'data-testid="plan-list"' in page.content
    assert client.get(reverse("inspection_plan", args=[w["plan"].pk])).status_code == 200
    assert client.get(reverse("inspection_plan_new") + "?template=stormwater").status_code == 200
    response = client.post(
        reverse("inspection_plan_new"),
        {
            "title": "Pipe cleaning (demo)",
            "kind": "maintenance",
            "schedule": "months",
            "every_months": "3",
            "remind_days": "14",
            "rain_days": "2",
            "checklist_text": "Flush the inlets",
        },
    )
    assert response.status_code == 302, response.content.decode()[:2000]
    inspection = svc.start_inspection(w["plan"], actor=w["board"])
    assert client.get(reverse("inspection_detail", args=[inspection.pk])).status_code == 200
    _answer_all(inspection, w["board"])
    svc.file_inspection(inspection, actor=w["board"])
    page = client.get(reverse("inspection_detail", args=[inspection.pk]))
    assert page.status_code == 200 and b'data-testid="filed-items"' in page.content


def test_system_never_records_an_inspection(w):
    with pytest.raises(PermissionDenied):
        svc.start_inspection(w["plan"], actor=SYSTEM)


# --- Release 0.144 review ---------------------------------------------------------------------


def test_a_storm_inspection_due_on_a_round_day_never_answers_the_round(w):
    """SIR-002: the Mar 1 round stays due when an after-storm inspection filed
    for the same day; the Declaration asks for both."""
    board = w["board"]
    plan = w["plan"]
    plan.rain_days = 10
    plan.save(update_fields=["rain_days"])
    storm = svc.start_inspection(
        plan, actor=board, reason=Reason.STORM, storm_on=FIXED_DAY - datetime.timedelta(days=1)
    )
    assert storm.round_due == datetime.date(2027, 3, 1)
    _answer_all(storm, board)
    svc.file_inspection(storm, actor=board)
    assert svc.next_round(plan) == datetime.date(2027, 3, 1)
    due = svc.due_list([plan])
    assert [(d.when, d.reason, d.inspection) for d in due] == [
        (datetime.date(2027, 3, 1), Reason.SCHEDULED, None)
    ]


def test_a_monthly_plan_from_the_31st_comes_back_to_the_31st():
    """SIR-003: counted from the start, so February's 28th doesn't stick."""
    plan = InspectionPlan(
        schedule="months", every_months=1, starts_on=datetime.date(2027, 1, 31), active=True
    )
    assert svc.due_dates(plan, datetime.date(2027, 1, 1), datetime.date(2027, 5, 31)) == [
        datetime.date(2027, 1, 31),
        datetime.date(2027, 2, 28),
        datetime.date(2027, 3, 31),
        datetime.date(2027, 4, 30),
        datetime.date(2027, 5, 31),
    ]


def test_reminders_and_rain_watch_rest_while_the_feature_is_off(w, monkeypatch):
    """SIR-004: no storm drafts or emails pointing at pages that are switched off."""
    from core import features
    from operations import rain_watch, tasks

    calls = []
    monkeypatch.setattr(svc, "send_reminders", lambda: calls.append("remind") or 1)
    monkeypatch.setattr(rain_watch, "check", lambda: calls.append("rain") or 1)
    features.set_feature("inspections", False, actor=SYSTEM)
    assert tasks.inspection_reminders(timestamp=0) == 0
    assert tasks.rain_watch(timestamp=0) == 0
    assert calls == []
    features.set_feature("inspections", True, actor=SYSTEM)
    assert tasks.inspection_reminders(timestamp=0) == 1
    assert tasks.rain_watch(timestamp=0) == 1
    assert calls == ["remind", "rain"]


def test_a_new_checklist_item_never_takes_a_removed_items_key():
    """SIR-006: answers and photos stay with their own item."""
    first = svc.parse_checklist("A\nB\nC")
    assert [i["key"] for i in first] == ["k1", "k2", "k3"]
    without_c = svc.parse_checklist("A\nB", old=first)
    with_d = svc.parse_checklist("A\nB\nD", old=without_c)
    assert [i["key"] for i in with_d][:2] == ["k1", "k2"]
    assert with_d[2]["key"] not in {"k1", "k2", "k3"}
    # Emptied and refilled (release review BUG-001): still a fresh key.
    emptied = svc.parse_checklist("", old=first)
    refilled = svc.parse_checklist("Mow the berm", old=emptied)
    assert refilled[0]["key"] not in {"k1", "k2", "k3"}


def test_the_records_pdf_never_calls_a_cancelled_work_order_open(client, w):
    """SIR-503: the finding is open again, without the cancelled order."""
    board = w["board"]
    inspection = svc.start_inspection(w["plan"], actor=board)
    key = w["plan"].checklist[3]["key"]
    _answer_all(inspection, board, problem_key=key)
    svc.add_photo(inspection, actor=board, uploaded=_photo(), item_key=key)
    svc.file_inspection(inspection, actor=board)
    finding = Finding.objects.get(inspection=inspection)
    wo = svc.finding_to_work_order(finding, actor=board)
    ops.WORK_ORDER.apply(wo, "cancel", actor=board, note="Wrong vendor scope")
    client.force_login(board)
    response = client.get(
        reverse("inspection_records"),
        {"make": "pdf", "start": "2027-01-01", "end": "2027-12-31"},
    )
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(response.content))
    text = " ".join(" ".join((p.extract_text() or "") for p in reader.pages).split())
    assert f"WO-{wo.pk} open" not in text
    assert "Open" in text


def _records_text(client, user, **extra) -> str:
    from pypdf import PdfReader

    client.force_login(user)
    response = client.get(
        reverse("inspection_records"),
        {"make": "pdf", "start": "2027-01-01", "end": "2027-12-31", **extra},
    )
    reader = PdfReader(io.BytesIO(response.content))
    return " ".join(" ".join((p.extract_text() or "") for p in reader.pages).split())


def test_the_package_notes_a_schedule_change_in_the_period(client, w):
    """Catch-up #267: rounds not done follow the schedule as it is now, so a
    change of schedule during the period is named under the table."""
    text = _records_text(client, w["board"])
    assert "The schedule changed during" not in text
    plan = w["plan"]
    plan.remind_days = plan.remind_days + 1  # not the schedule: no note
    plan.save()
    assert "The schedule changed during" not in _records_text(client, w["board"])
    plan.schedule = "months"
    plan.every_months = 5
    plan.save()
    text = _records_text(client, w["board"])
    assert "The schedule changed during or after this period (Feb 20" in text
    assert "follow the schedule as it is now" in text


def test_the_cost_section_says_it_follows_the_current_contract(client, w):
    """Catch-up #266: the invoices come from the plan's current contract and places."""
    text = _records_text(client, w["board"], costs="1")
    assert "Costs in this period (approved invoices)" in text
    assert "current contract and places" in text


def test_a_schedule_change_after_the_period_is_noted_too(client, w):
    """Stand-in SIR-505: the rows follow today's schedule, so a change made after
    the period's end is named as well."""
    from pypdf import PdfReader

    plan = w["plan"]
    plan.schedule = "months"
    plan.every_months = 5
    plan.save()
    client.force_login(w["board"])
    response = client.get(
        reverse("inspection_records"),
        {"make": "pdf", "start": "2026-01-01", "end": "2026-12-31"},
    )
    reader = PdfReader(io.BytesIO(response.content))
    text = " ".join(" ".join((p.extract_text() or "") for p in reader.pages).split())
    assert "The schedule changed during or after this period (Feb 20, 2027)" in text


def test_a_reminder_of_a_round_is_needed_only_until_it_is_filed(w):
    """D-STILL-NEEDED: the digest asks again."""
    from core import reminders

    (due, *_rest) = svc.due_list([w["plan"]], window=False)
    needed = reminders.ref("inspection", due.plan.pk, due.reason, due.when.isoformat())
    assert reminders.needed(needed)
    assert not reminders.needed(reminders.ref("inspection", due.plan.pk, due.reason, "2020-01-01"))
    svc.set_plan_active(w["plan"], False, actor=w["board"])
    assert not reminders.needed(needed)
