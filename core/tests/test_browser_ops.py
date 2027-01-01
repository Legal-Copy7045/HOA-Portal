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
from core.tests.ops_pages import ops_page

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path; the owner's starting values
    (D181 addendum) are tested in core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "server.guarded_task")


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


# D168: the server's secrets and the recovery kit ask; the file store
# asks only to remove the local copies, the extra tunnel connectors never.
FRESH_PAGES = [
    p
    for p in GUARDED_PAGES
    if p[0] not in ("system_repair", "file_store") and p[1] != ["tunnel_orphans"]
]


@pytest.mark.parametrize(("name", "args"), FRESH_PAGES)
def test_a_fresh_second_factor_is_needed(client, admin, name, args):
    _mfa(client, admin, age=40 * 60)  # older than the Medium window (30 minutes)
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
    _mfa(client, board2, age=40 * 60)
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
    assert second.state == State.REFUSED and second.summary == "Canceled."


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


def test_setup_mode_reads_the_real_setup_mode():
    """BUG-001: browser_ops.setup_mode() is core.setup_mode.on(), nothing else."""
    from core import setup_mode

    assert browser_ops.setup_mode() is False
    setup_mode.start()
    assert setup_mode.on() and browser_ops.setup_mode() is True


def test_setup_mode_lets_one_board_member_approve_alone(client, admin, board2):
    """Real setup mode (D112): a board member with a fresh second factor
    completes a guarded server task alone, recorded as approved alone, and the
    board is told why."""
    from django.core import mail

    from core import setup_mode

    setup_mode.start()
    _mfa(client, admin)
    mail.outbox.clear()
    client.post(reverse("server_secret", args=["rotate_kek"]), {"confirm": "ROTATE"})
    task = HostTask.objects.get()
    assert task.state == State.REQUESTED and HostTaskDecision.objects.get(task=task).alone
    assert setup_mode.approved_alone(task, "server_task")
    assert AuditEvent.objects.filter(action="setup_mode.approved_alone").exists()
    told = [m for m in mail.outbox if "Server task: Rotate the key-encryption key" in m.subject]
    assert told and "the portal is in setup mode" in told[0].body


def test_setup_mode_alone_needs_a_fresh_factor(admin, board2, rf):
    """In setup mode a factor older than the window (one clock, D168) does
    not let one person complete it alone: it waits for a second board member."""
    from core import setup_mode

    setup_mode.start()
    stale = _fresh_request(rf, admin)
    stale.session["account_authentication_methods"][0]["at"] = time.time() - 31 * 60
    assert not browser_ops.approves_alone(admin, stale)
    assert browser_ops.approves_alone(admin, _fresh_request(rf, admin))
    assert not browser_ops.approves_alone(admin)  # no request, no fresh factor


def test_setup_mode_alone_is_for_board_members_only(rf, board2):
    """A sysadmin who is not on the board waits for a board member, even in
    setup mode with a fresh factor."""
    from core import setup_mode

    setup_mode.start()
    sysadmin = _with_mfa(make_member(roles=[Role.SYSADMIN]))
    assert not browser_ops.alone_in_setup_mode(sysadmin, _fresh_request(rf, sysadmin))
    assert not browser_ops.approves_alone(sysadmin, _fresh_request(rf, sysadmin))


def test_outside_setup_mode_a_second_board_member_is_needed(admin, board2, rf):
    task = browser_ops.request(
        admin, Kind.ROTATE_KEK, request=_fresh_request(rf, admin), confirmation="ROTATE"
    )
    assert task.state == State.APPROVAL
    assert not HostTaskDecision.objects.filter(task=task).exists()


def test_board_notices_are_never_held_in_a_digest(admin, board2, rf, monkeypatch):
    """BUG-003: approval requests and 'went ahead alone' notices are urgent."""
    from comms import notify

    calls = []
    monkeypatch.setattr(notify, "mail_board", lambda *a, **k: calls.append(k) or 1)
    browser_ops.request(
        admin, Kind.ROTATE_KEK, request=_fresh_request(rf, admin), confirmation="ROTATE"
    )
    assert calls and all(k.get("urgent") is True for k in calls)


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
    page = ops_page(client, "system_status").content.decode()
    assert "Your recovery kit is out of date" in page


def test_a_rotation_between_making_and_downloading_the_kit_makes_it_stale(
    client, admin, rf, agent_key
):
    """CodeRabbit sweep: the kit holds the keys read when it was made, so a
    rotation finished before the download still makes it out of date."""
    task, _ = _make_kit(admin, rf, agent_key, made=timezone.now() - datetime.timedelta(hours=4))
    HostTask.objects.create(
        kind=Kind.ROTATE_KEK,
        requested_by=admin,
        state=State.SUCCEEDED,
        finished_at=timezone.now() - datetime.timedelta(hours=2),
    )
    _mfa(client, admin)
    client.post(reverse("recovery_kit_download", args=[task.pk]), {"format": "txt"})
    task.refresh_from_db()
    assert task.downloaded_at is not None
    assert recovery_kit.status()["state"] == "stale"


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
    from core import setup_mode

    setup_mode.start()  # a new server (EXP-002)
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

    from core import setup_mode

    setup_mode.start()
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


BACKUP_KEY = "TESTONLYbackupkey" * 4  # nosec B105 - fictional
KIT_KEK = "TESTONLYkitkek00" * 4  # nosec B105 - fictional
READ = {
    "BACKUP_S3_READ_BUCKET": "oak-backups",
    "BACKUP_S3_READ_ENDPOINT_URL": "https://kit-endpoint.example.com",
    "BACKUP_S3_READ_REGION": "auto",
    "BACKUP_S3_READ_ACCESS_KEY_ID": "TESTONLYreadkey1",
    "BACKUP_S3_READ_SECRET_ACCESS_KEY": "TESTONLYreadsecret000",  # nosec B105 - fictional
}


def _kit(ids=True):
    note = ss.kit_note({"made": "2026-11-29T10:00Z"}, BACKUP_KEY, KIT_KEK, READ)
    stated = ss.kit_ids(BACKUP_KEY, KIT_KEK, READ) if ids else ""
    return ss.encrypt_kit(note, PASSPHRASE, "2026-11-29T10:00Z", stated)


def _upload(client, armored):
    from django.core.files.uploadedfile import SimpleUploadedFile

    return client.post(
        reverse("recovery_kit_restore"),
        {
            "kit": SimpleUploadedFile("kit.txt", armored.encode()),
            "passphrase": PASSPHRASE,
            "confirm": "RESTORE",
        },
        follow=True,
    )


def test_restore_from_a_kit_is_refused_on_a_server_already_set_up(client, admin, rf, agent_key):
    """EXP-002: no setup mode (an upgraded server) or setup complete: the page
    offers no form, a post asks for nothing, and the service refuses."""
    from core import recovery_kit, setup_mode

    _mfa(client, admin)
    page = client.get(reverse("recovery_kit_restore")).content.decode()
    assert 'data-testid="restore-not-new"' in page and 'name="passphrase"' not in page
    response = _upload(client, _kit())
    assert "only for a new server" in response.content.decode()
    assert not HostTask.objects.exists()
    with pytest.raises(host_tasks.HostTaskRefused, match="only for a new server"):
        browser_ops.request(
            admin,
            Kind.RESTORE_KIT,
            request=_fresh_request(rf, admin),
            confirmation="RESTORE",
            sealed_input="v1:x",
            payload=_kit(),
        )
    setup_mode.start()
    setup_mode.mark_complete_for_demo()  # setup complete: never new again
    assert not recovery_kit.server_is_new()
    assert recovery_kit.restore_problem() == recovery_kit.NOT_NEW_WORDS


def test_kit_restore_approval_is_refused_once_the_server_is_set_up(
    client, admin, board2, agent_key, settings
):
    """Asked for on a new server (waiting for board2: admin is no board member
    with a fresh check here, so not alone), then setup ended: approval refused."""
    from core import setup_mode
    from core.models import SetupModeEvent

    setup_mode.start()
    sysadmin = _with_mfa(make_member(roles=[Role.SYSADMIN]))
    _mfa(client, sysadmin)
    _upload(client, _kit())
    task = HostTask.objects.get()
    assert task.state == State.APPROVAL
    SetupModeEvent.objects.create(kind=SetupModeEvent.Kind.ENDED_EARLY, reason="test")
    _mfa(client, board2)
    page = client.get(reverse("host_task_detail", args=[task.pk])).content.decode()
    assert "only for a new server" in page
    client.post(reverse("host_task_detail", args=[task.pk]), {"action": "approve"})
    task.refresh_from_db()
    assert task.state == State.APPROVAL
    assert not HostTaskDecision.objects.filter(task=task, decision="approve").exists()


def test_the_approver_sees_what_a_kit_restore_would_replace(
    client, admin, board2, agent_key, settings
):
    """EXP-002: the backup key and KEK ids, now and from the kit, and the
    off-site endpoint host; never a key."""
    from core import recovery_kit, setup_mode

    settings.CREDENTIALS_KEK = "TESTONLYserverkek" * 3
    UpdateStatus.objects.filter(pk=1).update(host_security={"backup_key_id": "0123456789abcdef"})
    setup_mode.start()
    sysadmin = _with_mfa(make_member(roles=[Role.SYSADMIN]))
    _mfa(client, sysadmin)
    _upload(client, _kit())
    task = HostTask.objects.get()
    _mfa(client, board2)
    page = client.get(reverse("host_task_detail", args=[task.pk])).content.decode()
    assert 'data-testid="kit-replaces"' in page
    assert "0123456789abcdef" in page and ss.key_id(BACKUP_KEY) in page
    assert recovery_kit.key_id(settings.CREDENTIALS_KEK) in page and ss.key_id(KIT_KEK) in page
    assert "kit-endpoint.example.com" in page
    assert BACKUP_KEY not in page and KIT_KEK not in page and settings.CREDENTIALS_KEK not in page
    # An older kit states no ids: the page says so.
    HostTask.objects.filter(pk=task.pk).update(payload=_kit(ids=False))
    page = client.get(reverse("host_task_detail", args=[task.pk])).content.decode()
    assert "not stated (a kit made before 0.52.1)" in page


def test_web_and_agent_key_ids_agree():
    from core import recovery_kit

    for value in (BACKUP_KEY, KIT_KEK, " padded\n"):
        assert recovery_kit.key_id(value) == ss.key_id(value)
    assert recovery_kit.kit_ids(_kit()) == {
        "backup": ss.key_id(BACKUP_KEY),
        "kek": ss.key_id(KIT_KEK),
        "endpoint": "kit-endpoint.example.com",
    }
    assert recovery_kit.kit_ids(_kit(ids=False)) is None


def test_an_older_kit_without_ids_is_accepted_with_a_clear_warning(
    client, admin, board2, agent_key
):
    """0.53.0 full check: a kit made before 0.52.1 states no key ids; it is
    still accepted, and the approver is told plainly what that means."""
    from core import recovery_kit, setup_mode

    setup_mode.start()
    sysadmin = _with_mfa(make_member(roles=[Role.SYSADMIN]))
    _mfa(client, sysadmin)
    _upload(client, _kit(ids=False))
    task = HostTask.objects.get()
    assert task.state == HostTask.State.APPROVAL
    _mfa(client, board2)
    page = client.get(reverse("host_task_detail", args=[task.pk])).content.decode()
    assert 'data-testid="kit-no-ids"' in page
    assert "does not say which keys it holds (made before 0.52.1)" in page
    assert "Make a new kit on the old server if you can." in page
    # A kit that states its ids gets no such warning.
    HostTask.objects.filter(pk=task.pk).update(payload=_kit())
    page = client.get(reverse("host_task_detail", args=[task.pk])).content.decode()
    assert 'data-testid="kit-no-ids"' not in page
    assert recovery_kit.no_ids_warning(HostTask(payload="")) == ""


@pytest.mark.parametrize(
    "url, host",
    [
        ("https://kit-endpoint.example.com", "kit-endpoint.example.com"),
        ("https://kit-endpoint.example.com/", "kit-endpoint.example.com"),
        ("https://Kit-Endpoint.EXAMPLE.com/oak-backups/path", "kit-endpoint.example.com"),
        ("https://kit-endpoint.example.com:8443/x", "kit-endpoint.example.com"),
        ("http://kit-endpoint.example.com:9000", "kit-endpoint.example.com"),
        ("", "none"),
        ("ftp://kit-endpoint.example.com", "none"),
    ],
)
def test_web_and_agent_read_the_endpoint_host_alike(url, host):
    """0.53.0 full check: one rule on both sides (http or https, any port
    and path, lowercased, the host only)."""
    from core import recovery_kit

    assert recovery_kit.endpoint_host(url) == host
    assert ss._endpoint_host(url) == host


def test_the_endpoint_now_is_the_read_endpoint_and_none_matches_none(monkeypatch):
    """The "now" endpoint is the one a kit made now would carry: none until
    the read-only key is saved, so a kit made without one shows no change."""
    from core import offsite, recovery_kit

    monkeypatch.setattr(offsite, "endpoint", lambda: "https://KIT-endpoint.example.com:443/b/")
    monkeypatch.setattr(offsite, "read_only_configured", lambda: False)
    assert recovery_kit.current_ids()["endpoint"] == "none"
    no_read = ss.kit_ids(BACKUP_KEY, KIT_KEK, {})
    assert no_read.endswith("endpoint=none")
    task = HostTask(payload=ss.encrypt_kit("x", PASSPHRASE, "2026-11-29T10:00Z", no_read))
    row = next(r for r in recovery_kit.replacement_rows(task) if "endpoint" in r["label"])
    assert (row["now"], row["kit"], row["changes"]) == ("none", "none", False)
    monkeypatch.setattr(offsite, "read_only_configured", lambda: True)
    assert recovery_kit.current_ids()["endpoint"] == "kit-endpoint.example.com"
    task = HostTask(payload=_kit())
    row = next(r for r in recovery_kit.replacement_rows(task) if "endpoint" in r["label"])
    assert (row["now"], row["kit"], row["changes"]) == (
        "kit-endpoint.example.com",
        "kit-endpoint.example.com",
        False,
    )
    # The agent stores the read endpoint lowercased, without a trailing slash.
    raw = {
        "bucket": "oak-backups",
        "endpoint": "https://KIT-endpoint.example.com/",
        "access_key_id": "TESTONLYreadkey1",
        "secret_access_key": "TESTONLYreadsecret000",  # nosec B105 - fictional
    }
    assert ss.read_access(raw)["BACKUP_S3_READ_ENDPOINT_URL"] == "https://kit-endpoint.example.com"


def test_the_agent_refuses_a_kit_whose_stated_ids_are_not_its_keys():
    """A kit's ids are authenticated (associated data) and kit-open checks
    them against the keys inside, so the approver's view cannot be faked."""
    note = ss.kit_note({"made": "2026-11-29T10:00Z"}, BACKUP_KEY, KIT_KEK, READ)
    lying = ss.kit_ids("TESTONLYotherbackup" * 3, KIT_KEK, READ)
    armored = ss.encrypt_kit(note, PASSPHRASE, "2026-11-29T10:00Z", lying)
    note2, ids = ss.open_kit(armored, PASSPHRASE)
    with pytest.raises(ss.Refused, match="do not match"):
        ss.check_ids(ids, ss.kit_secrets(note2))
    # A header line changed after the fact fails the authentication.
    tampered = _kit().replace("endpoint=kit-endpoint.example.com", "endpoint=none")
    with pytest.raises(ss.Refused, match="changed"):
        ss.open_kit(tampered, PASSPHRASE)
    good_note, good_ids = ss.open_kit(_kit(), PASSPHRASE)
    ss.check_ids(good_ids, ss.kit_secrets(good_note))  # the true ids pass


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
    assert "No recovery kit saved yet" in ops_page(client, "system_status").content.decode()
    assert "Save a recovery kit" in [i.title for i in items_for(admin)]
    task, _ = _make_kit(admin, rf, agent_key)
    client.post(reverse("recovery_kit_download", args=[task.pk]), {"format": "txt"})
    assert recovery_kit.status()["state"] == "current"
    assert "Save a recovery kit" not in [i.title for i in items_for(admin)]
    assert "No recovery kit saved yet" not in ops_page(client, "system_status").content.decode()


def test_the_review_step_says_who_saved_the_kit(client, admin, rf, agent_key):
    task, _ = _make_kit(admin, rf, agent_key)
    _mfa(client, admin)
    client.post(reverse("recovery_kit_download", args=[task.pk]), {"format": "txt"})
    page = client.get(reverse("setup_step", args=["review"])).content.decode()
    from core.people import display_name

    assert f"by {display_name(admin)}" in page and "Recovery kit saved on" in page
    assert admin.email not in page  # by name, never the email (0.91 follow-up)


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
    assert "re-run the portal's installer in repair mode" in page
    assert "the emergency sheet describes" in page
    # D117: the page names no command or script, only the sheet.
    assert "sudo" not in page and ".sh" not in page and "curl" not in page
    assert 'data-testid="repair-install"' in ops_page(client, "system_status").content.decode()


def test_the_repair_page_is_never_shown_to_others(client):
    old = timezone.now() - datetime.timedelta(hours=2)
    _status(agent_seen_at=old, watchdog_seen_at=old)
    board = make_member(board=True)
    client.force_login(board)
    assert client.get(reverse("system_repair")).status_code == 403


def test_orphan_tunnel_connectors_show_on_system_status(client, admin):
    _status(agent_seen_at=timezone.now(), host_security={"tunnel_orphans": "2"})
    _mfa(client, admin)
    page = ops_page(client, "system_status").content.decode()
    assert "2 extra tunnel connectors on the server" in page
    client.post(reverse("server_secret", args=["tunnel_orphans"]), {"confirm": "on"})
    assert HostTask.objects.get().state == State.REQUESTED  # no approval needed


# --- The audit hash key is not offered --------------------------------------------


def test_audit_hash_key_rotation_is_not_offered():
    assert not any("audit" in k for k in browser_ops.GUARDED)
    from core.keys_views import SERVER_ONLY

    row = next(r for r in SERVER_ONLY if r[0] == "AUDIT_HASH_KEY")
    assert row[3] is None and "never rotated" in row[2]


def test_the_requester_sees_waiting_not_an_approve_button(client, admin, board2):
    """Owner report 2026-12-12: the one who asked sees "Waiting for another
    board member" (and Cancel), never Approve; another board member sees
    Approve and no waiting note."""
    _mfa(client, admin)
    client.post(reverse("server_secret", args=["rotate_kek"]), {"confirm": "ROTATE"})
    task = HostTask.objects.get()
    page = client.get(reverse("host_task_detail", args=[task.pk])).content.decode()
    assert 'data-testid="host-task-waiting-other"' in page
    assert 'value="approve"' not in page and 'value="cancel"' in page
    _mfa(client, board2)
    page = client.get(reverse("host_task_detail", args=[task.pk])).content.decode()
    assert 'value="approve"' in page and "host-task-waiting-other" not in page
