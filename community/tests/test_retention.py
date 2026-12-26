"""Retention of former owners' contact details (Milestone 4)."""

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import retention, services
from community.models import (
    Account,
    BoardSeat,
    ContactMethod,
    ContactProfile,
    Ownership,
    RetentionRun,
    Role,
    RoleAssignment,
    SeatEndReason,
    SeatType,
)
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access
from governance.models import Committee, CommitteeKind, CommitteeMembership

pytestmark = pytest.mark.django_db


def _with_details(person, phone="555-0101"):
    with system_access("test"):
        ContactProfile.objects.create(
            person=person,
            phone=phone,
            mailing_address="1 Elsewhere Road",
            in_directory=True,
            directory_show_phone=True,
        )
    services.add_contact_method(person, kind="email", value="old@example.com", actor=SYSTEM)


def _former_owner(left_days_ago: int, lot=None):
    person = PersonFactory()
    lot = lot or LotFactory()
    services.record_ownership(person=person, lot=lot, start_date=days_ago(3000), actor=SYSTEM)
    ownership = Ownership.objects.unscoped("t").get(person=person, lot=lot)
    services.end_ownership(ownership, end_date=days_ago(left_days_ago), actor=SYSTEM)
    _with_details(person)
    return person


def _profile(person):
    return ContactProfile.objects.unscoped("t").get(person=person)


def test_rule_is_registered_with_a_default_and_guidance():
    from community.pa_law import guide
    from community.rules import REGISTRY

    assert REGISTRY["retention.former_owner_contact_days"].default == "730"
    assert guide("retention.former_owner_contact_days") is not None
    assert retention.retention_days() == 730


def test_clears_contact_details_of_long_gone_owners_only():
    gone = _former_owner(800)
    recent = _former_owner(100)
    current = PersonFactory()
    services.record_ownership(
        person=current, lot=LotFactory(), start_date=days_ago(900), actor=SYSTEM
    )
    _with_details(current)
    due = retention.candidates()
    assert [c.person for c in due] == [gone]

    result = retention.run(actor=SYSTEM)
    assert (result.people, result.profiles_cleared, result.methods_removed) == (1, 1, 1)
    profile = _profile(gone)
    assert profile.phone == "" and profile.mailing_address == ""
    assert not (profile.in_directory or profile.directory_show_phone)
    assert not ContactMethod.objects.unscoped("t").filter(person=gone).exists()
    # Name and login identity kept; the others untouched.
    gone.refresh_from_db()
    assert gone.display_name
    assert _profile(recent).phone == "555-0101"
    assert _profile(current).phone == "555-0101"
    event = AuditEvent.objects.get(action="retention.run")
    assert event.metadata["people"] == 1 and event.metadata["mode"] == "scheduled"
    assert "555" not in str(event.metadata) and gone.display_name not in str(event.metadata)
    # A second run finds nothing more to clear.
    assert retention.run(actor=SYSTEM).people == 0


def test_person_who_still_owns_another_lot_is_untouched():
    person = _former_owner(800)
    services.record_ownership(
        person=person, lot=LotFactory(), start_date=days_ago(10), actor=SYSTEM
    )
    assert retention.candidates() == []
    retention.run(actor=SYSTEM)
    assert _profile(person).phone == "555-0101"


def test_board_members_and_role_holders_are_untouched():
    board_user = make_member(board=True)
    manager_user = make_member(roles=[Role.MANAGER])
    for user in (board_user, manager_user):
        person = user.person
        lot = LotFactory()
        services.record_ownership(person=person, lot=lot, start_date=days_ago(3000), actor=SYSTEM)
        ownership = Ownership.objects.unscoped("t").get(person=person, lot=lot)
        services.end_ownership(ownership, end_date=days_ago(900), actor=SYSTEM)
        _with_details(person)
    assert retention.candidates() == []


def test_active_contact_keeps_details_and_dormant_contact_is_cleared():
    lot = LotFactory()
    owner = PersonFactory()
    services.record_ownership(person=owner, lot=lot, start_date=days_ago(3000), actor=SYSTEM)
    account = Account.objects.unscoped("t").get(lot=lot, closed_on__isnull=True)
    tenant = PersonFactory()
    services.add_account_contact(
        account, person=tenant, kind="tenant", start_date=days_ago(2000), actor=SYSTEM
    )
    _with_details(tenant)
    assert retention.candidates() == []
    # The lot was sold long ago: the account went dormant, so the contact ended.
    Account.objects.unscoped("t").filter(pk=account.pk).update(closed_on=days_ago(800))
    Ownership.objects.unscoped("t").filter(person=owner).update(end_date=days_ago(800))
    due = {c.person.pk for c in retention.candidates()}
    assert tenant.pk in due


def test_zero_days_switches_it_off():
    _former_owner(800)
    services.set_rule(
        key="retention.former_owner_contact_days",
        value="0",
        citation="Board resolution 2027-11",
        actor=SYSTEM,
    )
    assert retention.candidates() == []
    assert retention.run(actor=SYSTEM) is None


def test_never_touches_records():
    """Only the profile and contact methods change: no ledger, ARC, vote or
    audit row is edited or removed."""
    from ledger import services as ledger
    from ledger.models import LedgerEntry

    lot = LotFactory()
    person = _former_owner(800, lot=lot)
    ledger.post_charge(
        lot=lot, kind="other_charge", amount_cents=500, description="Old fine", actor=SYSTEM
    )
    before_ledger = list(LedgerEntry.objects.unscoped("t").values_list("pk", "amount_cents"))
    before_audit = AuditEvent.objects.count()
    retention.run(actor=SYSTEM)
    assert list(LedgerEntry.objects.unscoped("t").values_list("pk", "amount_cents")) == (
        before_ledger
    )
    assert AuditEvent.objects.count() == before_audit + 1
    assert Ownership.objects.unscoped("t").filter(person=person).exists()


def test_runs_are_append_only():
    result = retention.run(actor=SYSTEM)
    with pytest.raises(AppendOnlyError):
        result.save()
    with pytest.raises(AppendOnlyError):
        RetentionRun.objects.all().delete()


def test_board_page_preview_and_run(client):
    board = make_member(board=True)
    owner = make_member(lots=[LotFactory()])
    gone = _former_owner(800)
    client.force_login(owner)
    assert client.get(reverse("retention")).status_code == 403
    assert client.post(reverse("retention_run")).status_code == 403
    assert _profile(gone).phone == "555-0101"
    client.force_login(board)
    page = client.get(reverse("retention")).content.decode()
    assert gone.display_name in page and "Due at the next run (1)" in page
    assert _profile(gone).phone == "555-0101"  # the preview changes nothing
    client.post(reverse("retention_run"))
    assert _profile(gone).phone == ""
    run = RetentionRun.objects.get()
    assert run.ran_by == board
    assert AuditEvent.objects.get(action="retention.run").metadata["mode"] == "manual"


def test_sysadmin_and_manager_cannot_run_it():
    for user in (make_member(roles=[Role.SYSADMIN]), make_member(roles=[Role.MANAGER])):
        with pytest.raises(PermissionDenied):
            retention.run(actor=user)


def test_daily_task_runs_as_the_system():
    from community.tasks import contact_retention

    _former_owner(800)
    assert contact_retention(timestamp=0) == 1


def test_text_message_number_is_cleared_too():
    """Review R2-006."""
    from django.utils import timezone

    person = _former_owner(800)
    ContactProfile.objects.unscoped("t").filter(person=person).update(
        sms_number="+15555550123", sms_opt_in=True, sms_verified_at=timezone.now()
    )
    retention.run(actor=SYSTEM)
    profile = _profile(person)
    assert profile.sms_number == "" and not profile.sms_opt_in and profile.sms_verified_at is None


def test_the_photo_and_every_directory_choice_are_cleared_too(
    monkeypatch, django_capture_on_commit_callbacks
):
    """D-PRIVACY-POLICY: the public policy says so. A photo or a listing alone
    is enough to be cleared."""
    from community import profile_photo

    gone = []
    monkeypatch.setattr(profile_photo, "_delete_file", gone.append)
    person = _former_owner(800)
    ContactProfile.objects.unscoped("t").filter(person=person).update(
        phone="",
        mailing_address="",
        directory_show_phone=False,
        photo="profile-photos/x.jpg",
        directory_show_photo=True,
        resident_in_directory=True,
    )
    with django_capture_on_commit_callbacks(execute=True):
        retention.run(actor=SYSTEM)
    profile = _profile(person)
    assert not profile.photo and gone == ["profile-photos/x.jpg"]
    assert not profile.directory_show_photo and not profile.resident_in_directory


def test_the_preview_names_a_text_number_left_on_its_own(client):
    """SIR-542: the board sees what Clear now will take."""
    person = _former_owner(800)
    ContactProfile.objects.unscoped("t").filter(person=person).update(
        phone="", mailing_address="", directory_show_phone=False, sms_number="+12155550123"
    )
    client.force_login(make_member(board=True))
    html = client.get(reverse("retention")).content.decode()
    row = html.split('data-label="Will clear"', 1)[1].split("</td>", 1)[0]
    assert "text-message number" in row and "phone;" not in row


# --- A former manager or board member who never had a home (#623, D-STAFF-CELL) ---


def _seat(person, ended_on):
    BoardSeat.objects.create(
        person=person,
        seat_type=SeatType.OWNER_ELECTED,
        term_start=days_ago(900),
        ended_on=ended_on,
        end_reason=SeatEndReason.RESIGNED if ended_on else "",
    )


def _staff(ended: int | None, *, seat=False):
    person = PersonFactory()
    end = None if ended is None else days_ago(ended)
    with system_access("test"):
        if seat:
            _seat(person, end)
        else:
            RoleAssignment.objects.create(
                person=person, role=Role.MANAGER, start_date=days_ago(900), end_date=end
            )
        ContactProfile.objects.create(
            person=person,
            phone="555-0101",
            sms_number="+16105550123",
            sms_verified_at=timezone.now(),
            sms_opt_in=True,
        )
    return person


@pytest.mark.parametrize("seat", [False, True])
def test_a_former_staff_members_cell_number_goes_after_90_days(seat):
    due, recent, current = _staff(90, seat=seat), _staff(89), _staff(None)
    assert retention.staff_cells() == [due.pk]
    assert retention.clear_staff_cells(actor=SYSTEM) == 1
    after = _profile(due)
    assert (after.sms_number, after.sms_verified_at, after.sms_opt_in) == ("", None, False)
    assert after.phone == "555-0101"  # only the cell number for texts
    assert _profile(recent).sms_number and _profile(current).sms_number
    event = AuditEvent.objects.get(action="retention.staff_cells")
    assert event.metadata == {"days": 90, "people": 1}
    # Nothing left to do: no second event.
    assert retention.clear_staff_cells(actor=SYSTEM) == 0
    assert AuditEvent.objects.filter(action="retention.staff_cells").count() == 1


def test_a_cell_number_stays_while_anything_is_held_or_due_to_start():
    seat, later, committee = _staff(200), _staff(200), _staff(200)
    with system_access("test"):
        _seat(seat, None)
        RoleAssignment.objects.create(person=later, role=Role.MANAGER, start_date=days_ago(-10))
        CommitteeMembership.objects.create(
            committee=Committee.objects.create(
                name="Lights", kind=CommitteeKind.SOCIAL, created_by=make_member()
            ),
            person=committee,
            start_date=days_ago(300),
        )
    assert retention.staff_cells() == []


def test_people_who_had_a_home_keep_the_boards_rule():
    person = _staff(200)
    services.record_ownership(
        person=person, lot=LotFactory(), start_date=days_ago(3000), actor=SYSTEM
    )
    services.end_ownership(
        Ownership.objects.unscoped("t").get(person=person), end_date=days_ago(200), actor=SYSTEM
    )
    assert retention.staff_cells() == []


def test_the_nightly_task_clears_cell_numbers_also_with_the_rule_off(monkeypatch):
    from community import tasks

    person = _staff(120)
    monkeypatch.setattr(retention, "retention_days", lambda: 0)
    assert tasks.contact_retention(0) == 1
    assert _profile(person).sms_number == ""
