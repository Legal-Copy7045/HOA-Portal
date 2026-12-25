"""keep_logins export/import around a demo reseed (decision D53): the real
logins come back with the same ids, password hashes, MFA authenticators,
person and sysadmin role; demo logins never leave; audited."""

from __future__ import annotations

import copy
import io
import json
import time

import pytest
from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from django.core.management import CommandError, call_command
from django.test import RequestFactory

from accounts import keep_logins
from accounts.models import User
from audit.models import AuditEvent
from community import services
from community.models import Person, Role, RoleAssignment
from community.tests.factories import make_member
from core.models import Heartbeat, HostTask
from core.policy import SYSTEM, is_sysadmin
from core.scoping import system_access

pytestmark = pytest.mark.django_db

SHIFT = 100_000


@pytest.fixture
def world(settings):
    settings.SEED_DEMO_ALLOWED = True
    admin = make_member(roles=[Role.SYSADMIN], email="real.admin@portal-test.invalid")
    admin.set_password("a long test passphrase")
    admin.save()
    Authenticator.objects.create(
        user=admin, type="webauthn", data={"name": "Laptop", "credential": {"id": "abc"}}
    )
    Authenticator.objects.create(user=admin, type="recovery_codes", data={"seed": "s", "used": 0})
    EmailAddress.objects.create(user=admin, email=admin.email, verified=True, primary=True)
    owner = make_member(email="real.owner@portal-test.invalid")  # a non-demo login too
    demo_person = services.record_person(
        display_name="Avery Applewood (demo)", email="demo001@example.com", actor=SYSTEM
    )
    demo_user = User.objects.create_user("demo-board0@example.com")
    services.link_login(demo_person, demo_user, actor=SYSTEM)
    task = HostTask.objects.create(kind="reseed_demo", dataset="fresh_start", requested_by=admin)
    HostTask.objects.filter(pk=task.pk).update(state="running")
    HostTask.objects.create(kind="backup", requested_by=demo_user, state="succeeded")
    Heartbeat.objects.create(name="backup_local", at=task.requested_at)
    return {"admin": admin, "owner": owner, "demo": demo_user, "task": task}


def _moved(data: dict) -> dict:
    """The same export, as if into a fresh database: ids and emails that are
    free here, and the old running task gone (a real reseed empties the
    database first)."""
    HostTask.objects.filter(state="running").update(state="failed")
    data = copy.deepcopy(data)
    for user in data["users"]:
        user["id"] += SHIFT
        user["email"] = "moved." + user["email"]
        for e in user["email_addresses"]:
            e["email"] = "moved." + e["email"]
        if user["person"]:
            user["person"]["display_name"] += " (kept)"
        status = user.get("login_status") or {}
        if isinstance(status.get("by_id"), int):
            status["by_id"] += SHIFT
    for task in data["tasks"]:
        task["id"] += SHIFT
        task["requested_by_id"] += SHIFT
    return data


def test_export_keeps_real_logins_only(world):
    data = keep_logins.export_data()
    emails = [u["email"] for u in data["users"]]
    assert world["admin"].email in emails and world["owner"].email in emails
    assert "demo-board0@example.com" not in emails
    admin = next(u for u in data["users"] if u["email"] == world["admin"].email)
    assert admin["id"] == world["admin"].pk
    assert {a["type"] for a in admin["authenticators"]} == {"totp", "webauthn", "recovery_codes"}
    assert admin["roles"] == [
        {
            "role": "sysadmin",
            "start_date": admin["roles"][0]["start_date"],
            "end_date": None,
            "citation": "",
        }
    ]
    owner = next(u for u in data["users"] if u["email"] == world["owner"].email)
    assert owner["roles"] == []
    # Only tasks the kept logins started; the backup heartbeat.
    assert [t["id"] for t in data["tasks"]] == [world["task"].pk]
    assert [h["name"] for h in data["heartbeats"]] == ["backup_local"]


def test_ended_sysadmin_roles_are_not_carried(world):
    from community.models import today

    with system_access("t"):
        RoleAssignment.objects.filter(person__user=world["admin"]).update(end_date=today())
    admin = next(u for u in keep_logins.export_data()["users"] if u["id"] == world["admin"].pk)
    assert admin["roles"] == []


def test_a_scheduled_role_end_is_carried(world):
    """CodeRabbit sweep (signin-security F005): a sysadmin role ending tomorrow still
    ends tomorrow after a reseed, never stays open."""
    import datetime

    from community.models import today

    end = today() + datetime.timedelta(days=1)
    with system_access("t"):
        RoleAssignment.objects.filter(person__user=world["admin"]).update(end_date=end)
    data = keep_logins.export_data()
    admin = next(u for u in data["users"] if u["id"] == world["admin"].pk)
    assert admin["roles"][0]["end_date"] == end.isoformat()
    keep_logins.import_data(_moved(data))
    with system_access("t"):
        kept = RoleAssignment.objects.get(person__user_id=world["admin"].pk + SHIFT)
    assert kept.end_date == end


def test_the_export_file_is_the_owners_only(world, tmp_path):
    """CodeRabbit sweep (signin-security F007): password hashes never readable by others."""
    import os
    import stat

    from django.core.management import call_command

    out = tmp_path / "logins.json"
    out.write_text("old")
    os.chmod(out, 0o644)
    call_command("keep_logins", "export", "--out", str(out))
    assert stat.S_IMODE(os.stat(out).st_mode) == 0o600
    assert '"users"' in out.read_text()


def test_round_trip_restores_login_mfa_person_role_and_task(world):
    data = _moved(keep_logins.export_data())
    logins, tasks = keep_logins.import_data(data)
    assert (logins, tasks) == (2, 1)
    admin_id = world["admin"].pk + SHIFT
    user = User.objects.get(pk=admin_id)  # same id: passkeys name their login by id
    assert user.email == "moved." + world["admin"].email
    assert user.check_password("a long test passphrase")
    old = {a.type: a.data for a in Authenticator.objects.filter(user=world["admin"]).order_by("pk")}
    new = {a.type: a.data for a in Authenticator.objects.filter(user=user)}
    assert new == old
    assert EmailAddress.objects.get(user=user).verified
    with system_access("t"):
        person = Person.objects.get(user=user)
        assert person.display_name.endswith("(kept)")
        roles = RoleAssignment.objects.filter(person=person).active()
        assert list(roles.values_list("role", flat=True)) == ["sysadmin"]
    assert is_sysadmin(user)
    task = HostTask.objects.get(pk=world["task"].pk + SHIFT)
    assert (task.kind, task.dataset, task.state, task.requested_by_id) == (
        "reseed_demo",
        "fresh_start",
        "running",
        admin_id,
    )
    # New rows continue after the kept ids.
    later = User.objects.create_user("later@portal-test.invalid")
    assert later.pk > admin_id
    event = AuditEvent.objects.get(action="system.logins_kept")
    assert event.metadata == {"count": 2, "tasks": 1, "status_carried": 0}


def test_import_refuses_ids_or_emails_already_taken(world):
    data = keep_logins.export_data()
    with pytest.raises(keep_logins.KeepLoginsError, match="already exists"):
        keep_logins.import_data(data)
    with pytest.raises(keep_logins.KeepLoginsError, match="this version"):
        keep_logins.import_data({"format": 99})


def test_commands_round_trip_through_stdout_and_stdin(world, capsys, monkeypatch):
    call_command("keep_logins", "export", "--out", "-")
    text = capsys.readouterr().out
    data = json.loads(text)
    assert "demo-board0@example.com" not in text
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(_moved(data))))
    out = io.StringIO()
    call_command("keep_logins", "import", "--in", "-", stdout=out)
    assert "Kept 2 real login(s) and 1 server task record(s)." in out.getvalue()


def test_commands_refuse_unless_demo_allowed(world, settings):
    settings.SEED_DEMO_ALLOWED = False
    with pytest.raises(CommandError, match="SEED_DEMO_ALLOWED"):
        call_command("keep_logins", "export", "--out", "-")
    with pytest.raises(keep_logins.KeepLoginsError):
        keep_logins.import_data({"format": 1, "users": []})


# --- Security holds and cool-downs survive a reseed (D-RESEED) ----------------------------


def test_security_holds_and_lockouts_are_kept(world):
    import datetime

    from django.core.cache import cache
    from django.db import connection
    from django.utils import timezone

    from accounts.models import AccountRecovery, AuthenticatorHold, PhoneCodeEvent, PhoneSignIn

    admin = world["admin"]
    now = timezone.now()
    passkey = Authenticator.objects.get(user=admin, type="webauthn")
    AuthenticatorHold.objects.create(
        user=admin,
        authenticator=passkey,
        kind="webauthn",
        active_from=now + datetime.timedelta(hours=20),
    )
    PhoneSignIn.objects.create(
        user=admin, number="+15555550100", usable_from=now + datetime.timedelta(hours=10)
    )
    PhoneCodeEvent.objects.create(
        user=admin, kind=PhoneCodeEvent._meta.get_field("kind").choices[0][0]
    )
    AccountRecovery.objects.create(
        subject=admin,
        wait_hours=72,
        lock_hours=48,
        ready_at=now - datetime.timedelta(hours=2),
        expires_at=now + datetime.timedelta(days=7),
        completed_at=now - datetime.timedelta(hours=1),
    )
    cache.set("axes-test-lockout", 5, 600)  # a sign-in lockout, as stored
    cache.set("gone", 1, -1)  # expired: not carried

    data = _moved(keep_logins.export_data())
    with connection.cursor() as cursor:
        cursor.execute("DELETE FROM hoa_cache")
    keep_logins.import_data(data)

    user = User.objects.get(pk=admin.pk + SHIFT)
    new_passkey = Authenticator.objects.get(user=user, type="webauthn")
    hold = AuthenticatorHold.objects.unscoped("t").get(authenticator=new_passkey)
    assert hold.active_from > now  # still held: never lifted by a reseed
    phone = PhoneSignIn.objects.unscoped("t").get(user=user)
    assert phone.usable_from > now
    assert PhoneCodeEvent.objects.unscoped("t").filter(user=user).count() == 1
    from accounts import recovery

    assert recovery.locked_until(user) is not None
    assert cache.get("axes-test-lockout") == 5
    assert cache.get("gone") is None
    # Nothing personal in the cache copy beyond what the cache itself held.
    assert all(set(r) == {"key", "value", "expires"} for r in data["cache"])


def _switch_off(user):
    User.objects.filter(pk=user.pk).update(is_active=False)


def test_a_suspended_login_keeps_its_suspension_across_a_reseed(world):
    """D-SUSPEND/D-RESEED: one new row by the portal restores the state, an
    emergency suspension keeps its automatic-lift time and still lifts."""
    import datetime

    from django.utils import timezone

    from accounts import suspension
    from accounts.models import LoginEventKind, LoginReason, LoginStatusEvent

    admin, owner = world["admin"], world["owner"]
    lifts = timezone.now() + datetime.timedelta(hours=5)
    LoginStatusEvent.objects.create(
        subject=admin,
        kind=LoginEventKind.SUSPENDED,
        reason=LoginReason.COMPROMISED,
        note="board-only note",
        emergency=True,
        expires_at=lifts,
        switched_off=True,
    )
    LoginStatusEvent.objects.create(
        subject=owner, kind=LoginEventKind.SUSPENDED, reason=LoginReason.MISUSE, switched_off=True
    )
    _switch_off(admin)
    _switch_off(owner)

    data = _moved(keep_logins.export_data())
    assert "board-only note" not in keep_logins.dumps(data)  # never the note
    keep_logins.import_data(data)

    new_admin = User.objects.get(pk=admin.pk + SHIFT)
    new_owner = User.objects.get(pk=owner.pk + SHIFT)
    assert not new_admin.is_active and not new_owner.is_active
    with system_access("t"):
        rows = list(LoginStatusEvent.objects.filter(subject__in=[new_admin, new_owner]))
    assert len(rows) == 2
    assert all(r.by_id is None and r.note == keep_logins.CARRIED_NOTE for r in rows)
    # Suspended by nobody kept: marked so two board members confirm it (BUG-004).
    assert all(r.suspender_unknown and r.switched_off for r in rows)
    state = suspension.state_of(new_admin)
    assert state.suspended and state.waiting_confirmation
    assert state.lifts_at == lifts  # the original automatic-lift time
    owner_state = suspension.state_of(new_owner)
    assert owner_state.suspended and not owner_state.waiting_confirmation
    assert owner_state.suspension.reason == LoginReason.MISUSE
    assert AuditEvent.objects.get(action="system.logins_kept").metadata["status_carried"] == 2

    # The 24-hour rule still runs: lifted by itself at the same time, and the
    # homeowner's suspension does not lift by itself.
    # (Two: the old database's row is still here in this test, beside the carried one.)
    assert suspension.auto_lift_expired(now=lifts + datetime.timedelta(minutes=1)) == 2
    assert User.objects.get(pk=new_admin.pk).is_active
    assert not User.objects.get(pk=new_owner.pk).is_active


def test_a_confirmed_suspension_comes_back_as_a_lasting_one(world):
    import datetime

    from django.utils import timezone

    from accounts import suspension
    from accounts.models import LoginEventKind, LoginReason, LoginStatusEvent

    admin = world["admin"]
    first = LoginStatusEvent.objects.create(
        subject=admin,
        kind=LoginEventKind.SUSPENDED,
        reason=LoginReason.LEFT,
        emergency=True,
        expires_at=timezone.now() + datetime.timedelta(hours=3),
    )
    LoginStatusEvent.objects.create(subject=admin, kind=LoginEventKind.CONFIRMED, refers_to=first)
    _switch_off(admin)
    keep_logins.import_data(_moved(keep_logins.export_data()))
    state = suspension.state_of(User.objects.get(pk=admin.pk + SHIFT))
    assert state.suspended and not state.waiting_confirmation and state.lifts_at is None


def test_a_removed_login_stays_removed_and_a_locked_one_gets_no_row(world):
    from accounts import suspension
    from accounts.models import LoginEventKind, LoginReason, LoginStatusEvent

    admin, owner = world["admin"], world["owner"]
    LoginStatusEvent.objects.create(
        subject=owner, kind=LoginEventKind.REMOVAL_APPROVED, reason=LoginReason.LEFT
    )
    _switch_off(owner)
    _switch_off(admin)  # the break-glass lock: no event, none made up
    keep_logins.import_data(_moved(keep_logins.export_data()))
    new_owner = User.objects.get(pk=owner.pk + SHIFT)
    assert suspension.state_of(new_owner).removed is not None
    with system_access("t"):
        assert not LoginStatusEvent.objects.filter(subject_id=admin.pk + SHIFT).exists()


def test_an_active_login_never_gets_a_status_row(world):
    from accounts.models import LoginStatusEvent

    data = _moved(keep_logins.export_data())
    data["users"][0]["login_status"] = {"removed": True, "reason": "left"}  # a hand-edited file
    keep_logins.import_data(data)
    with system_access("t"):
        assert not LoginStatusEvent.objects.exists()


def test_a_kept_suspender_is_carried_over_and_still_cannot_confirm_alone(world):
    """BUG-004: the board member who made the emergency suspension is kept,
    so the carried row names them and they still can't confirm it alone."""
    import datetime

    from django.utils import timezone

    from accounts import suspension
    from accounts.models import LoginEventKind, LoginReason, LoginStatusEvent

    admin = world["admin"]
    suspender = make_member(board=True, email="real.board@portal-test.invalid")
    LoginStatusEvent.objects.create(
        subject=admin,
        kind=LoginEventKind.SUSPENDED,
        reason=LoginReason.COMPROMISED,
        emergency=True,
        expires_at=timezone.now() + datetime.timedelta(hours=5),
        by=suspender,
        switched_off=True,
    )
    _switch_off(admin)
    data = _moved(keep_logins.export_data())
    status = next(u for u in data["users"] if u["id"] == admin.pk + SHIFT)["login_status"]
    assert status["by_id"] == suspender.pk + SHIFT and status["switched_off"] is True
    keep_logins.import_data(data)
    new_admin = User.objects.get(pk=admin.pk + SHIFT)
    new_suspender = User.objects.get(pk=suspender.pk + SHIFT)
    carried = suspension.state_of(new_admin).suspension
    assert carried.by_id == new_suspender.pk and not carried.suspender_unknown
    # A board member again in the new data, they still can't confirm their
    # own emergency suspension alone.
    from community.models import SeatType
    from community.tests.factories import days_ago

    with system_access("t"):
        person = Person.objects.get(user=new_suspender)
    services.record_board_seat(
        person=person, seat_type=SeatType.OWNER_ELECTED, term_start=days_ago(1), actor=SYSTEM
    )
    Authenticator.objects.get_or_create(user=new_suspender, type="totp", defaults={"data": {}})
    request = RequestFactory().post("/")
    request.user = new_suspender
    request.session = {
        "account_authentication_methods": [{"method": "mfa", "type": "totp", "at": time.time()}]
    }
    with pytest.raises(suspension.SuspensionError, match="second board member"):
        suspension.confirm(carried, actor=new_suspender, request=request)


def test_a_suspender_who_is_not_kept_is_unknown_and_a_missing_flag_never_switches_on(world):
    import datetime

    from django.utils import timezone

    from accounts import suspension
    from accounts.models import LoginEventKind, LoginReason, LoginStatusEvent

    admin = world["admin"]
    LoginStatusEvent.objects.create(
        subject=admin,
        kind=LoginEventKind.SUSPENDED,
        reason=LoginReason.COMPROMISED,
        emergency=True,
        expires_at=timezone.now() + datetime.timedelta(hours=5),
        by=world["demo"],  # a demo login: never kept
        switched_off=True,
    )
    _switch_off(admin)
    data = _moved(keep_logins.export_data())
    status = next(u for u in data["users"] if u["id"] == admin.pk + SHIFT)["login_status"]
    del status["switched_off"]  # an older or hand-edited file
    keep_logins.import_data(data)
    new_admin = User.objects.get(pk=admin.pk + SHIFT)
    carried = suspension.state_of(new_admin).suspension
    assert carried.by_id is None and carried.suspender_unknown and not carried.switched_off
    later = timezone.now() + datetime.timedelta(hours=6)
    suspension.auto_lift_expired(now=later)
    assert not User.objects.get(pk=new_admin.pk).is_active
