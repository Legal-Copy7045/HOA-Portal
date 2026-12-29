"""Catch-up part 44 (#712): files on an ARC request, and the clock while the board waits."""

import datetime

import pytest
from django.contrib.messages import get_messages
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from arc import services, signoffs
from arc.models import ArcState
from arc.tests import test_arc
from arc.tests import test_two_votes_send_back as base
from arc.tests.test_catch_up_part43 import _drop_role
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access
from documents.attachments import attachments_for
from documents.tests.helpers import pdf
from governance.models import AgendaItem

pytestmark = pytest.mark.django_db
w = test_arc.w
rw = base.w


@pytest.mark.parametrize("decided", [False, True])
def test_a_signed_form_is_added_only_while_the_request_is_open(client, w, decided):
    req = test_arc.submitted(w)
    if decided:
        services.decide(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    before = attachments_for(req).count()
    client.force_login(w["owner"])
    client.post(
        reverse("arc_signoff_action", args=[req.pk, "upload_form"]), {"file": pdf("signed.pdf")}
    )
    assert attachments_for(req).count() == before + (not decided)


@pytest.mark.parametrize(
    "label", ["Signed acknowledgment form", "signed  acknowledgement FORM", "Signed sign-off form"]
)
def test_a_plan_cannot_carry_a_signed_forms_name(client, w, label):
    req = services.create_request(
        lot=w["lot"], title="Rear fence", description="4 ft black", actor=w["owner"]
    )
    client.force_login(w["owner"])
    page = client.post(
        reverse("arc_attach", args=[req.pk]), {"file": pdf("plans.pdf"), "label": label}
    )
    assert not attachments_for(req).exists()
    assert "Choose another description" in " ".join(str(m) for m in get_messages(page.wsgi_request))
    client.post(reverse("arc_attach", args=[req.pk]), {"file": pdf("plans.pdf"), "label": "Plans"})
    assert signoffs.neighbor_files(req).count() == 1


@pytest.mark.parametrize("clock", [True, False])
def test_the_agenda_item_says_when_the_clock_would_approve(rw, monkeypatch, clock):
    real = services.rule
    monkeypatch.setattr(
        services, "rule", lambda key, *a: clock if key == "arc.deemed_approval" else real(key, *a)
    )
    req = base.in_review(rw)
    for who in ("r2", "r3", "neighbor_reviewer"):
        _drop_role(rw[who])
    base.near_deadline(req)
    services.refer_short_requests()
    req.refresh_from_db()
    item = AgendaItem.objects.unscoped("t").get(source_key="arc_referral", source_id=req.pk)
    due = req.review_due_on
    said = f"Decide it by {due:%B} {due.day}, {due.year}"
    assert (said in item.description) is clock


def test_a_new_date_on_the_agenda_item_keeps_what_the_board_wrote(rw, monkeypatch):
    real = services.rule
    monkeypatch.setattr(
        services, "rule", lambda key, *a: True if key == "arc.deemed_approval" else real(key, *a)
    )
    req = base.in_review(rw)
    for who in ("r2", "r3", "neighbor_reviewer"):
        _drop_role(rw[who])
    base.near_deadline(req)
    services.refer_short_requests()
    items = AgendaItem.objects.unscoped("t").filter(source_key="arc_referral", source_id=req.pk)
    words = items.get().description.replace("with the minutes reference", "with the minutes")
    items.update(description=words + " Bring the site plan.")
    req.refresh_from_db()
    old = req.review_due_on
    req.referred_stage, req.review_due_on = "", old + datetime.timedelta(days=9)
    req.save(update_fields=["referred_stage", "review_due_on"])
    assert services.refer_if_short(req, "review")
    text, due = items.get().description, req.review_due_on
    assert f"Decide it by {due:%B} {due.day}, {due.year}" in text and text.count("Decide it") == 1
    assert text.endswith("Bring the site plan.")


@pytest.mark.parametrize("step", ["owner_files", "permit_files", "affected_lots", "add_home"])
def test_every_step_takes_the_locks_of_a_request_in_one_order(w, monkeypatch, step):
    """One that took the row first and one that took it last could wait for each other."""
    monkeypatch.setattr("documents.attachments.attach_many", lambda *a, **k: 0)
    monkeypatch.setattr(services, "permit_required_kinds", lambda req: ["fence"])
    req = services.create_request(
        lot=w["lot"], title="Rear fence", description="4 ft black", actor=w["owner"]
    )
    if step in ("affected_lots", "add_home"):
        req = test_arc.submitted(w)
    board, home = make_member(board=True), LotFactory()
    with system_access("t"):
        homes = [*req.affected_lots.all(), home]
    run = {
        "owner_files": lambda: services.add_owner_files(req, [], actor=w["owner"], request=None),
        "permit_files": lambda: services.add_permit_files(req, [], actor=w["owner"], request=None),
        "affected_lots": lambda: services.set_affected_lots(req, homes, actor=board),
        "add_home": lambda: signoffs.add_signoff_lot(req, home, actor=board),
    }[step]
    with CaptureQueriesContext(connection) as seen:
        run()
    sql = [q["sql"] for q in seen.captured_queries]
    held = next(i for i, q in enumerate(sql) if "pg_advisory_xact_lock" in q)
    row = next(i for i, q in enumerate(sql) if "FOR UPDATE" in q and '"arc_arcrequest"' in q)
    assert held < row
