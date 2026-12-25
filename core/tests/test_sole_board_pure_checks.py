"""Review 0.85.0 finding 6 (0.84.0 L4): ``core.conflicts.own_matter()`` is a
pure check. Evaluating it (the register import's check step, list filters,
``shares_a_home``, page reads on a form sent) records nothing; the sole board
member's step is recorded as approved alone (D177) only where it is taken:
``conflicts.refuse``, ``Workflow.apply`` and the services that record their
step. A check never raises when a second board member was seated meanwhile.
All data here is fictional."""

from __future__ import annotations

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from audit.models import AuditEvent
from community import register_import as ri
from community.models import RegisterImport
from community.tests.factories import LotFactory, make_member
from core import conflicts, sole_board
from core.models import SoloApproval
from core.scoping import system_access
from core.tests.test_sole_board import HEADER, _mfa, _person, fresh, stale
from documents.models import ScanResult

pytestmark = pytest.mark.django_db


def _nothing_recorded():
    return (
        not SoloApproval.objects.exists()
        and not AuditEvent.objects.filter(action="sole_board.approved_alone").exists()
    )


@pytest.fixture
def sole_home():
    lot = LotFactory()
    return make_member(board=True, lots=[lot]), lot


def test_own_matter_on_a_form_sent_reads_false_and_writes_nothing(sole_home):
    board, lot = sole_home
    request = fresh(board)
    with sole_board.serving(request):
        assert conflicts.own_matter(board, lot) is False
        assert conflicts.own_matter(board, lot) is False
        assert conflicts.acting_as_staff(board, lot, "lot.view_all") is True
    assert _nothing_recorded()


def test_without_a_fresh_check_it_is_still_their_own_matter(sole_home):
    board, lot = sole_home
    with sole_board.serving(stale(board)):
        assert conflicts.own_matter(board, lot) is True
    assert _nothing_recorded()


def test_shares_a_home_writes_nothing(sole_home):
    board, lot = sole_home
    housemate = make_member(lots=[lot])
    with sole_board.serving(fresh(board)):
        assert conflicts.shares_a_home(board, _person(housemate)) is False
    with sole_board.serving(stale(board)):
        assert conflicts.shares_a_home(board, _person(housemate)) is True
    assert _nothing_recorded()


def test_a_check_never_raises_when_a_second_member_was_seated_meanwhile(sole_home, monkeypatch):
    """0.84.0 L5 made ``record()`` refuse once the board grew; a check is pure,
    so it reads its answer and never fails the page with a 403."""
    board, lot = sole_home
    monkeypatch.setattr(sole_board, "board_people_now", lambda: {1, 2})
    with sole_board.serving(fresh(board)):
        assert conflicts.own_matter(board, lot) is False
        assert conflicts.shares_a_home(board, _person(make_member(lots=[lot]))) is False
    assert _nothing_recorded()


def test_refuse_still_records_the_step_taken(sole_home):
    board, lot = sole_home
    conflicts.refuse(board, lot, area="account", action="t", request=fresh(board))
    row = SoloApproval.objects.get()
    assert row.action == "account.t" and row.by_id == board.pk
    event = AuditEvent.objects.get(action="sole_board.approved_alone")
    assert event.actor_id == board.pk


def test_record_own_step_records_once_per_matter_and_never_for_others(sole_home):
    board, lot = sole_home
    request = fresh(board)
    conflicts.record_own_step(board, lot, area="interest", action="post", request=request)
    conflicts.record_own_step(board, lot, area="interest", action="post", request=request)
    conflicts.record_own_step(board, LotFactory(), area="interest", action="post", request=request)
    assert list(SoloApproval.objects.values_list("action", flat=True)) == ["interest.post"]
    # A page read records nothing.
    get = fresh(board)
    get.method = "GET"
    conflicts.record_own_step(board, lot, area="interest", action="post", request=get)
    assert SoloApproval.objects.count() == 1


def test_record_own_step_needs_the_fresh_check(sole_home):
    """Without it the step is refused, never taken with no record (#574)."""
    board, lot = sole_home
    with pytest.raises(conflicts.OwnMatterError):
        conflicts.record_own_step(board, lot, area="interest", action="post", request=stale(board))
    assert _nothing_recorded()


def test_the_register_imports_check_step_records_nothing(client, monkeypatch):
    """The upload (the check, nothing applied) by the sole board member whose
    own home is in the file writes no approved-alone record; the run does."""
    monkeypatch.setattr(ri, "scan", lambda f: (ScanResult.CLEAN, "test"))
    importer = make_member(board=True)
    mine = _person(importer)
    _mfa(client, importer)
    text = f"{HEADER}\n9,118 Fictional Lane,Me Myself,{mine.email},2018-01-05,\n"
    upload = SimpleUploadedFile("register.csv", text.encode(), content_type="text/csv")
    client.post(reverse("register_import"), {"file": upload})
    with system_access("t"):
        record = RegisterImport.objects.latest("id")
    page = client.get(reverse("register_import_detail", args=[record.pk]))
    assert page.status_code == 200
    assert _nothing_recorded()
    client.post(
        reverse("register_import_run", args=[record.pk]), {"expect": page.context["fingerprint"]}
    )
    assert SoloApproval.objects.filter(action="self_grant.ownership").exists()


def test_a_workflow_list_on_a_form_sent_records_nothing_and_the_step_does(sole_home):
    """``Workflow.available`` (buttons) is a check; ``Workflow.apply`` records
    the step in its own transaction."""
    from compliance import services as compliance

    board, lot = sole_home
    request = fresh(board)
    with sole_board.serving(request):
        violation = compliance.report(
            lot=lot, category="parking", description="Trailer", actor=board
        )
    before = SoloApproval.objects.count()
    with sole_board.serving(request):
        steps = compliance.VIOLATION.available(violation, board)
        compliance.VIOLATION.blocked(violation, board)
    assert SoloApproval.objects.count() == before
    staff_steps = [t for t in steps if conflicts.staff_permission(t.permission)]
    assert staff_steps, "a new violation has a staff step"
    t = next((s for s in staff_steps if not s.note_required), staff_steps[0])
    compliance.VIOLATION.apply(
        violation, t.action, actor=board, note="Seen from the street", request=request
    )
    action = f"{compliance.VIOLATION.name}.{t.action}"
    assert SoloApproval.objects.filter(action=action).count() == 1
