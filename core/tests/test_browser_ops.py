"""Server set-up from the browser (D136): every guarded server task's
authorization (sysadmin only, a fresh second factor, a second board member),
setup-mode rules, the one-time input sealed for the agent (never stored,
logged or audited), the recovery kit (one download, staleness, the setup
wizard's last step), and the pages."""

from __future__ import annotations

import datetime
import importlib.util
import logging
import sys
import time
from pathlib import Path

import pytest
from allauth.mfa.models import Authenticator
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import agent_seal, browser_ops, host_tasks, recovery_kit
from core.models import HostTask, HostTaskDecision, RecoveryKitDeferral, UpdateStatus

pytestmark = pytest.mark.django_db

Kind = HostTask.Kind
State = HostTask.State
TOKEN = "eyJ" + "TESTONLYfictionaltunneltoken" * 6  # fictional, never a real token
OLD_KEY = "TESTONLY-earlier-django-secret-key-0000000000000"  # nosec B105 - fictional
PASSPHRASE = "TESTONLY correct horse battery staple"  # nosec B105 - fictional


def _load_server_secrets():
    spec = importlib.util.spec_from_file_location(
        "server_secrets", Path("infra/poc/server_secrets.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["server_secrets"] = module
    spec.loader.exec_module(module)
    return module


ss = _load_server_secrets()


def _with_mfa(user):
    Authenticator.objects.get_or_create(
        user=user, type=Authenticator.Type.TOTP, defaults={"data": {}}
    )
    return user


def _mfa(client, user, *, age=0):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time() - age, "reauthenticated": True}
    ]
    session.save()


def _fresh_request(rf, user):
    request = rf.post("/")
    request.user = user
    request.session = {
        "account_authentication_methods": [{"method": "mfa", "type": "totp", "at": time.time()}]
    }
    return request


@pytest.fixture
def admin():
    return _with_mfa(make_member(roles=[Role.SYSADMIN], board=True))


@pytest.fixture
def board2():
    return _with_mfa(make_member(board=True))


@pytest.fixture
def agent_key(tmp_path):
    """The agent's key pair, as the agent would publish it."""
    key_file = tmp_path / "agent-key.pem"
    pem = ss.keygen(str(key_file))
    UpdateStatus.objects.update_or_create(
        pk=1, defaults={"agent_public_key": pem, "agent_seen_at": timezone.now()}
    )
    return key_file


def _all_text_in_db() -> str:
    """Every text and bytea column of every table, as one string (tests
    search it for a secret)."""
    chunks = []
    with connection.cursor() as cur:
        cur.execute(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND data_type IN ('text', 'character varying', "
            "'jsonb', 'bytea')"
        )
        for table, column in cur.fetchall():
            cur.execute(f'SELECT "{column}"::text FROM "{table}"')  # nosec B608
            chunks.extend(str(v) for (v,) in cur.fetchall() if v)
    return "\n".join(chunks)


# --- Who may ask --------------------------------------------------------------------


GUARDED_PAGES = [
    ("server_secret", ["rotate_secret_key"]),
    ("server_secret", ["rotate_db_password"]),
    ("server_secret", ["rotate_kek"]),
    ("server_secret", ["replace_tunnel_token"]),
    ("server_secret", ["restore_secret_key"]),
    ("server_secret", ["tunnel_orphans"]),
    ("recovery_kit", []),
    ("recovery_kit_restore", []),
    ("file_store", []),
    ("system_repair", []),
]


@pytest.mark.parametrize("who", ["owner", "manager", "board", "auditor"])
@pytest.mark.parametrize(("name", "args"), GUARDED_PAGES)
def test_only_sysadmins_open_the_pages(client, who, name, args):
    user = {
        "owner": lambda: make_member(lots=[LotFactory()]),
        "manager": lambda: make_member(roles=[Role.MANAGER]),
        "board": lambda: make_member(board=True),
        "auditor": lambda: make_member(roles=[Role.AUDITOR]),
    }[who]()
    _mfa(client, user)
    assert client.get(reverse(name, args=args)).status_code == 403
    assert client.post(reverse(name, args=args), {"confirm": "ROTATE"}).status_code == 403
    assert not HostTask.objects.exists()


@pytest.mark.parametrize(("name", "args"), [p for p in GUARDED_PAGES if p[0] != "system_repair"])
def test_a_fresh_second_factor_is_needed(client, admin, name, args):
    _mfa(client, admin, age=600)  # older than the 5-minute window
    response = client.get(reverse(name, args=args))
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    client.post(reverse(name, args=args), {"confirm": "ROTATE", "kind": "files_to_r2"})
    assert not HostTask.objects.exists()


@pytest.mark.parametrize(("name", "args"), GUARDED_PAGES)
def test_the_pages_open_for_a_sysadmin(client, admin, name, args):
    _mfa(client, admin)
    response = client.get(reverse(name, args=args))
    assert response.status_code == 200, name
    page = response.content.decode()
    assert "sudo " not in page and "infra/poc" not in page


def test_unknown_kind_is_404(client, admin):
    _mfa(client, admin)
    assert client.get(reverse("server_secret", args=["backup"])).status_code == 404
    assert client.get(reverse("server_secret", args=["rm_rf"])).status_code == 404


@pytest.mark.parametrize("kind", sorted(browser_ops.GUARDED))
def test_the_plain_start_button_never_starts_a_guarded_task(admin, kind):
    with pytest.raises(host_tasks.HostTaskRefused, match="own page"):
        host_tasks.request_task(admin, kind)
    assert not HostTask.objects.exists()


def test_the_server_tasks_form_redirects_guarded_kinds(client, admin):
    client.force_login(admin)
    response = client.post(reverse("server_tasks"), {"kind": "rotate_kek"})
    assert response.status_code == 302
    assert response["Location"] == reverse("server_secret", args=["rotate_kek"])
    assert not HostTask.objects.exists()


# --- A second board member ---------------------------------------------------------


def test_rotation_waits_for_another_board_member(client, admin, board2, mailoutbox):
    _mfa(client, admin)
    response = client.post(reverse("server_secret", args=["rotate_kek"]), {"confirm": "ROTATE"})
    task = HostTask.objects.get()
    assert response["Location"] == reverse("host_task_detail", args=[task.pk])
    assert task.state == State.APPROVAL and task.approved_at is None
    assert any("Approval needed" in m.subject for m in mailoutbox)
    event = AuditEvent.objects.get(action="system.task_requested")
    assert event.metadata == {"kind": "rotate_kek", "waits_for_board": True}
    # The requester cannot approve their own request.
    client.post(reverse("host_task_detail", args=[task.pk]), {"action": "approve"})
    task.refresh_from_db()
    assert task.state == State.APPROVAL
    assert not HostTaskDecision.objects.filter(decision="approve").exists()
    # Another board member approves, with a fresh second factor.
    _mfa(client, board2, age=600)
    client.post(reverse("host_task_detail", args=[task.pk]), {"action": "approve"})
    task.refresh_from_db()
    assert task.state == State.APPROVAL  # not fresh: nothing recorded
    _mfa(client, board2)
    client.post(reverse("host_task_detail", args=[task.pk]), {"action": "approve"})
    task.refresh_from_db()
    assert task.state == State.REQUESTED and task.approved_at is not None
    assert AuditEvent.objects.filter(
        action="system.task_decided", metadata__decision="approve"
    ).exists()


def test_a_board_member_may_refuse_and_the_requester_cancel(client, admin, board2):
    _mfa(client, admin)
    client.post(reverse("server_secret", args=["rotate_secret_key"]), {"confirm": "ROTATE"})
    task = HostTask.objects.get()
    _mfa(client, board2)
    client.post(reverse("host_task_detail", args=[task.pk]), {"action": "reject"})
    task.refresh_from_db()
    assert task.state == State.REFUSED and "Refused" in task.summary
    _mfa(client, admin)
    client.post(reverse("server_secret", args=["rotate_secret_key"]), {"confirm": "ROTATE"})
    second = HostTask.objects.exclude(pk=task.pk).get()
    client.post(reverse("host_task_detail", args=[second.pk]), {"action": "cancel"})
    second.refresh_from_db()
    assert second.state == State.REFUSED and second.summary == "Cancelled."


def test_the_typed_word_is_required(client, admin, board2):
    _mfa(client, admin)
    client.post(reverse("server_secret", args=["rotate_db_password"]), {"confirm": "rotate"})
    assert not HostTask.objects.exists()


def test_alone_when_nobody_else_could_approve_and_recorded(client, admin):
    _mfa(client, admin)
    client.post(reverse("server_secret", args=["rotate_db_password"]), {"confirm": "ROTATE"})
    task = HostTask.objects.get()
    assert task.state == State.REQUESTED
    decision = HostTaskDecision.objects.get(task=task)
    assert decision.alone and decision.by == admin and decision.decision == "approve"


def test_setup_mode_lets_one_board_member_approve_alone(client, admin, board2, monkeypatch):
    monkeypatch.setattr(browser_ops, "setup_mode", lambda: True)
    _mfa(client, admin)
    client.post(reverse("server_secret", args=["rotate_kek"]), {"confirm": "ROTATE"})
    task = HostTask.objects.get()
    assert task.state == State.REQUESTED and HostTaskDecision.objects.get(task=task).alone


def test_an_unapproved_request_lapses(admin, board2, rf):
    task = browser_ops.request(
        admin, Kind.ROTATE_KEK, request=_fresh_request(rf, admin), confirmation="ROTATE"
    )
    HostTask.objects.filter(pk=task.pk).update(
        requested_at=timezone.now() - datetime.timedelta(hours=49)
    )
    assert browser_ops.expire_stale() == 1
    task.refresh_from_db()
    assert task.state == State.REFUSED and "Lapsed" in task.summary


def test_a_waiting_request_does_not_block_other_tasks(admin, board2, rf):
    browser_ops.request(
        admin, Kind.ROTATE_KEK, request=_fresh_request(rf, admin), confirmation="ROTATE"
    )
    host_tasks.request_task(admin, Kind.HEALTH_CHECK)
    assert host_tasks.current().kind == Kind.HEALTH_CHECK


def test_board_my_items_list_requests_to_decide(admin, board2, rf):
    from core.my_items import items_for

    browser_ops.request(
        admin, Kind.ROTATE_KEK, request=_fresh_request(rf, admin), confirmation="ROTATE"
    )
    titles = [i.title for i in items_for(board2)]
    assert "Server task: Rotate the key-encryption key" in titles
    assert "Server task: Rotate the key-encryption key" not in [i.title for i in items_for(admin)]


# --- The tunnel token: sealed for the agent, never kept ------------------------------


def test_tunnel_token_is_sealed_for_the_agent_and_never_kept(
    client, admin, board2, agent_key, caplog
):
    caplog.set_level(logging.DEBUG)
    _mfa(client, admin)
    client.post(reverse("server_secret", args=["replace_tunnel_token"]), {"confirm": "REPLACE"})
    task = HostTask.objects.get()
    _mfa(client, board2)
    client.post(reverse("host_task_detail", args=[task.pk]), {"action": "approve"})
    task.refresh_from_db()
    assert task.state == State.INPUT
    # Only the requester enters it.
    response = client.post(
        reverse("host_task_detail", args=[task.pk]), {"action": "input", "value": TOKEN}
    )
    task.refresh_from_db()
    assert task.state == State.INPUT and not task.sealed_input
    _mfa(client, admin)
    response = client.post(
        reverse("host_task_detail", args=[task.pk]),
        {"action": "input", "value": f"sudo cloudflared service install {TOKEN}"},
        follow=True,
    )
    task.refresh_from_db()
    assert task.state == State.REQUESTED
    assert task.sealed_input.startswith("v1:")
    # Only the agent's private key opens it.
    assert ss.open_sealed(str(agent_key), task.sealed_input).decode() == TOKEN
    # Never in a response, the database, the audit log or the logs.
    assert TOKEN not in response.content.decode()
    assert TOKEN not in _all_text_in_db()
    assert TOKEN not in caplog.text
    event = AuditEvent.objects.get(action="system.task_input_given")
    assert event.metadata == {"kind": "replace_tunnel_token", "typed": True}


def test_a_bad_token_is_refused_and_not_sealed(client, admin, agent_key):
    _mfa(client, admin)
    client.post(reverse("server_secret", args=["replace_tunnel_token"]), {"confirm": "REPLACE"})
    task = HostTask.objects.get()
    assert task.state == State.INPUT  # nobody else could approve: recorded alone
    client.post(
        reverse("host_task_detail", args=[task.pk]),
        {"action": "input", "value": "eyJ$(rm -rf /)"},
    )
    task.refresh_from_db()
    assert task.state == State.INPUT and task.sealed_input == ""


def test_nothing_is_handed_over_without_the_agents_key(client, admin):
    _mfa(client, admin)
    client.post(reverse("server_secret", args=["replace_tunnel_token"]), {"confirm": "REPLACE"})
    task = HostTask.objects.get()
    client.post(reverse("host_task_detail", args=[task.pk]), {"action": "input", "value": TOKEN})
    task.refresh_from_db()
    assert task.state == State.INPUT and task.sealed_input == ""


def test_seal_refuses_a_weak_key():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    small = rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key()
    pem = small.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()
    UpdateStatus.objects.update_or_create(pk=1, defaults={"agent_public_key": pem})
    with pytest.raises(agent_seal.SealError):
        agent_seal.seal("x")


def test_restore_secret_key_takes_an_optional_key(client, admin, agent_key):
    _mfa(client, admin)
    client.post(reverse("server_secret", args=["restore_secret_key"]), {"confirm": "RESTORE"})
    task = HostTask.objects.get()
    client.post(reverse("host_task_detail", args=[task.pk]), {"action": "input", "value": ""})
    task.refresh_from_db()
    assert task.state == State.REQUESTED and task.sealed_input == ""
    task.state = State.SUCCEEDED
    task.save()
    client.post(reverse("server_secret", args=["restore_secret_key"]), {"confirm": "RESTORE"})
    second = HostTask.objects.exclude(pk=task.pk).get()
    client.post(
        reverse("host_task_detail", args=[second.pk]), {"action": "input", "value": OLD_KEY}
    )
    second.refresh_from_db()
    assert ss.open_sealed(str(agent_key), second.sealed_input).decode() == OLD_KEY
    assert OLD_KEY not in _all_text_in_db()


def test_the_pool_key_error_points_to_the_in_app_step():
    from core.error_words import CAUSES

    words = " ".join(CAUSES["PoolKeyError"])
    assert "Bring back an earlier secret key" in words and ".env" not in words


# --- Recovery kit -------------------------------------------------------------------


def _make_kit(admin, rf, agent_key, *, made=None):
    """Ask for a kit and play the agent: open the passphrase, make the kit
    with server_secrets.py, store the ciphertext."""
    sealed = agent_seal.seal(PASSPHRASE)
    task = browser_ops.request(
        admin,
        Kind.RECOVERY_KIT,
        request=_fresh_request(rf, admin),
        confirmation="on",
        sealed_input=sealed,
    )
    passphrase = ss.open_sealed(str(agent_key), task.sealed_input).decode()
    note = ss.kit_note(
        {"site": "Oak Creek Test", "version": "0.0.0", "made": "2026-11-29T10:00Z"},
        "TESTONLYbackupkey" * 4,
        "TESTONLYkek" * 4,
    )
    armored = ss.encrypt_kit(note, passphrase, "2026-11-29T10:00Z")
    HostTask.objects.filter(pk=task.pk).update(
        state=State.SUCCEEDED,
        sealed_input="",
        payload=armored,
        finished_at=made or timezone.now(),
    )
    task.refresh_from_db()
    return task, armored


def test_kit_round_trip_and_wrong_passphrase():
    note = ss.kit_note({"made": "2026-11-29T10:00Z"}, "TESTONLYbackupkey" * 4, "TESTONLYkek" * 4)
    armored = ss.encrypt_kit(note, PASSPHRASE, "2026-11-29T10:00Z")
    assert "TESTONLYkek" not in armored and armored.startswith(ss.KIT_MAGIC)
    opened = ss.decrypt_kit(armored, PASSPHRASE)
    assert ss.kit_secrets(opened) == {
        "BACKUP_ENCRYPTION_KEY": "TESTONLYbackupkey" * 4,
        "CREDENTIALS_KEK": "TESTONLYkek" * 4,
    }
    assert (
        "Restore from a recovery kit" in opened
        and "DJANGO_SECRET_KEY" not in opened.split("== Not in this kit")[0]
    )
    with pytest.raises(ss.Refused, match="Wrong passphrase"):
        ss.decrypt_kit(armored, PASSPHRASE + "x")
    tampered = armored.replace(armored.splitlines()[4][:8], "AAAAAAAA")
    with pytest.raises(ss.Refused):
        ss.decrypt_kit(tampered, PASSPHRASE)
    with pytest.raises(ss.Refused, match="passphrase"):
        ss.encrypt_kit(note, "short", "2026-11-29T10:00Z")


@pytest.mark.parametrize(
    ("passphrase", "ok"),
    [("x" * 15, False), ("x" * 16, True), ("one two three", False), ("a b c d e", True)],
)
def test_passphrase_rule_is_the_same_in_web_and_on_the_server(passphrase, ok):
    assert (recovery_kit.passphrase_problem(passphrase, passphrase) == "") is ok
    assert ss.passphrase_ok(passphrase) is ok


def test_kit_downloads_once_by_its_requester(client, admin, rf, agent_key, mailoutbox):
    task, armored = _make_kit(admin, rf, agent_key)
    other = _with_mfa(make_member(roles=[Role.SYSADMIN]))
    _mfa(client, other)
    client.post(reverse("recovery_kit_download", args=[task.pk]), {"format": "txt"})
    task.refresh_from_db()
    assert task.payload == armored  # not theirs
    _mfa(client, admin)
    response = client.post(reverse("recovery_kit_download", args=[task.pk]), {"format": "txt"})
    assert response.status_code == 200 and response.content.decode() == armored
    assert response["Cache-Control"] == "no-store"
    task.refresh_from_db()
    assert task.payload == "" and task.downloaded_at is not None
    again = client.post(reverse("recovery_kit_download", args=[task.pk]), {"format": "txt"})
    assert again.status_code == 302
    assert AuditEvent.objects.filter(action="system.recovery_kit_downloaded").count() == 1
    assert any("Recovery kit downloaded" in m.subject for m in mailoutbox)
    assert recovery_kit.status()["state"] == "current"
    # The plaintext keys are nowhere in the database.
    assert "TESTONLYkek" not in _all_text_in_db()


def test_kit_qr_sheet_holds_ciphertext_only(client, admin, rf, agent_key):
    task, _ = _make_kit(admin, rf, agent_key)
    _mfa(client, admin)
    response = client.post(reverse("recovery_kit_download", args=[task.pk]), {"format": "qr"})
    page = response.content.decode()
    assert "<svg" in page and "TESTONLYkek" not in page and "OAK-CREEK-RECOVERY-KIT" in page


def test_kit_expires_after_24_hours(client, admin, rf, agent_key):
    task, _ = _make_kit(admin, rf, agent_key, made=timezone.now() - datetime.timedelta(hours=25))
    _mfa(client, admin)
    client.post(reverse("recovery_kit_download", args=[task.pk]), {"format": "txt"})
    task.refresh_from_db()
    assert task.downloaded_at is None
    assert recovery_kit.expire_unclaimed() == 1


def test_kit_is_stale_after_a_kek_rotation(client, admin, rf, agent_key):
    task, _ = _make_kit(admin, rf, agent_key)
    _mfa(client, admin)
    client.post(reverse("recovery_kit_download", args=[task.pk]), {"format": "txt"})
    assert recovery_kit.status()["state"] == "current"
    HostTask.objects.create(
        kind=Kind.ROTATE_KEK,
        requested_by=admin,
        state=State.SUCCEEDED,
        finished_at=timezone.now() + datetime.timedelta(seconds=1),
    )
    assert recovery_kit.status()["state"] == "stale"
    page = client.get(reverse("system_status")).content.decode()
    assert "Your recovery kit is out of date" in page


def test_kit_request_needs_a_strong_passphrase(client, admin, agent_key):
    _mfa(client, admin)
    client.post(reverse("recovery_kit"), {"passphrase": "short", "again": "short"})  # nosec B105 - fictional, too short on purpose
    assert not HostTask.objects.exists()
    client.post(reverse("recovery_kit"), {"passphrase": PASSPHRASE, "again": PASSPHRASE + "!"})
    assert not HostTask.objects.exists()
    response = client.post(
        reverse("recovery_kit"), {"passphrase": PASSPHRASE, "again": PASSPHRASE}, follow=True
    )
    task = HostTask.objects.get()
    assert task.kind == Kind.RECOVERY_KIT and task.sealed_input.startswith("v1:")
    assert PASSPHRASE not in response.content.decode() and PASSPHRASE not in _all_text_in_db()


def test_kit_needs_a_second_board_member_outside_setup_mode(client, admin, board2, agent_key):
    _mfa(client, admin)
    client.post(reverse("recovery_kit"), {"passphrase": PASSPHRASE, "again": PASSPHRASE})
    assert HostTask.objects.get().state == State.APPROVAL


def test_restore_from_a_kit_end_to_end_with_a_fake_agent(client, admin, rf, agent_key):
    note = ss.kit_note({"made": "2026-11-29T10:00Z"}, "TESTONLYbackupkey" * 4, "TESTONLYkek" * 4)
    armored = ss.encrypt_kit(note, PASSPHRASE, "2026-11-29T10:00Z")
    _mfa(client, admin)
    from django.core.files.uploadedfile import SimpleUploadedFile

    client.post(
        reverse("recovery_kit_restore"),
        {
            "kit": SimpleUploadedFile("kit.txt", armored.encode()),
            "passphrase": PASSPHRASE,
            "confirm": "RESTORE",
        },
    )
    task = HostTask.objects.get()
    assert task.kind == Kind.RESTORE_KIT and task.state == State.REQUESTED
    assert task.payload == armored  # ciphertext only
    # The agent: opens the passphrase with its key, then the kit.
    passphrase = ss.open_sealed(str(agent_key), task.sealed_input).decode()
    keys = ss.kit_secrets(ss.decrypt_kit(task.payload, passphrase))
    assert keys["CREDENTIALS_KEK"] == "TESTONLYkek" * 4
    assert PASSPHRASE not in _all_text_in_db() and "TESTONLYkek" not in _all_text_in_db()


def test_restore_refuses_a_file_that_is_not_a_kit(client, admin, agent_key):
    from django.core.files.uploadedfile import SimpleUploadedFile

    _mfa(client, admin)
    client.post(
        reverse("recovery_kit_restore"),
        {
            "kit": SimpleUploadedFile("kit.txt", b"#!/bin/sh\nrm -rf /\n"),
            "passphrase": PASSPHRASE,
            "confirm": "RESTORE",
        },
    )
    assert not HostTask.objects.exists()


# --- The setup wizard's last step ---------------------------------------------------


def _review(client, data=None):
    return client.post(reverse("setup_step", args=["review"]), data or {})


def test_setup_finishes_only_with_a_kit_or_an_explicit_later(client, admin):
    from community import setup

    client.force_login(admin)
    _review(client)
    assert not setup.finished(setup.current_run())
    _review(client, {"defer_kit": "on"})
    assert setup.finished(setup.current_run())
    assert RecoveryKitDeferral.objects.get().by == admin
    assert AuditEvent.objects.filter(action="system.recovery_kit_deferred").exists()


def test_the_deferral_warning_stays_until_a_kit_is_downloaded(client, admin, rf, agent_key):
    from core.my_items import items_for

    recovery_kit.defer(admin)
    assert recovery_kit.status()["state"] == "deferred"
    _mfa(client, admin)
    assert "No recovery kit saved yet" in client.get(reverse("system_status")).content.decode()
    assert "Save a recovery kit" in [i.title for i in items_for(admin)]
    task, _ = _make_kit(admin, rf, agent_key)
    client.post(reverse("recovery_kit_download", args=[task.pk]), {"format": "txt"})
    assert recovery_kit.status()["state"] == "current"
    assert "Save a recovery kit" not in [i.title for i in items_for(admin)]
    assert "No recovery kit saved yet" not in client.get(reverse("system_status")).content.decode()


def test_the_review_step_says_who_saved_the_kit(client, admin, rf, agent_key):
    task, _ = _make_kit(admin, rf, agent_key)
    _mfa(client, admin)
    client.post(reverse("recovery_kit_download", args=[task.pk]), {"format": "txt"})
    page = client.get(reverse("setup_step", args=["review"])).content.decode()
    assert f"by {admin.email}" in page and "Recovery kit saved on" in page


# --- Repair, orphans, install command -----------------------------------------------


def _status(**fields):
    UpdateStatus.objects.update_or_create(pk=1, defaults=fields)


def test_repair_offers_and_the_installer_card_only_when_nothing_answers(client, admin):
    old = timezone.now() - datetime.timedelta(hours=2)
    _status(agent_seen_at=old, watchdog_seen_at=timezone.now())
    _mfa(client, admin)
    page = client.get(reverse("system_repair")).content.decode()
    assert "Repair the update agent" in page and 'data-testid="repair-by-installer"' not in page
    client.post(reverse("system_repair"), {"kind": "repair_agent"})
    assert HostTask.objects.get().kind == Kind.REPAIR_AGENT
    _status(agent_seen_at=old, watchdog_seen_at=old)
    page = client.get(reverse("system_repair")).content.decode()
    assert 'data-testid="repair-by-installer"' in page
    assert "re-run the portal's installer in repair mode" in page and "(step A4)" in page
    # D117: the page names no command or script, only the guide's step.
    assert "sudo" not in page and ".sh" not in page and "curl" not in page
    assert 'data-testid="repair-install"' in client.get(reverse("system_status")).content.decode()


def test_the_repair_page_is_never_shown_to_others(client):
    old = timezone.now() - datetime.timedelta(hours=2)
    _status(agent_seen_at=old, watchdog_seen_at=old)
    board = make_member(board=True)
    client.force_login(board)
    assert client.get(reverse("system_repair")).status_code == 403


def test_orphan_tunnel_connectors_show_on_system_status(client, admin):
    _status(agent_seen_at=timezone.now(), host_security={"tunnel_orphans": "2"})
    _mfa(client, admin)
    page = client.get(reverse("system_status")).content.decode()
    assert "2 extra tunnel connectors on the server" in page
    client.post(reverse("server_secret", args=["tunnel_orphans"]), {"confirm": "on"})
    assert HostTask.objects.get().state == State.REQUESTED  # no approval needed


# --- The audit hash key is not offered --------------------------------------------


def test_audit_hash_key_rotation_is_not_offered():
    assert not any("audit" in k for k in browser_ops.GUARDED)
    from core.keys_views import SERVER_ONLY

    row = next(r for r in SERVER_ONLY if r[0] == "AUDIT_HASH_KEY")
    assert row[3] is None and "never rotated" in row[2]
