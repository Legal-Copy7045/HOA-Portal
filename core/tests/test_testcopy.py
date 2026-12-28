"""The masked copy's journey (D132): encryption, signatures, the heartbeat and
the soak rule, and who may start the two server tasks."""

from __future__ import annotations

import datetime
import io
import os
import time
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import host_tasks, testcopy, testcopy_tasks
from core.models import HostTask, HostTaskDecision
from core.policy import SYSTEM


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path (the rows pinned below); the
    owner's starting values (D181 addendum) are tested in
    core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "server.guarded_task")


BOX_SEED = "11" * 32
PROD_SEED = "22" * 32
OTHER_SEED = "33" * 32
STAMP = "2026-11-29T0400Z"


def _seal(data: bytes, *, box_seed=BOX_SEED, prod_seed=PROD_SEED) -> bytes:
    out = io.BytesIO()
    testcopy.seal(
        io.BytesIO(data),
        out,
        box_key=testcopy.box_public(box_seed),
        signing_seed=prod_seed,
        stamp=STAMP,
        release="1.0.0",
    )
    return out.getvalue()


def _open(tmp_path, blob: bytes, *, seed=BOX_SEED, prod_seed=PROD_SEED) -> tuple[bytes, dict]:
    path = tmp_path / "copy.hoacopy"
    path.write_bytes(blob)
    out = io.BytesIO()
    info = testcopy.open_copy(
        str(path), out, seed=seed, production_key=testcopy.production_public(prod_seed)
    )
    return out.getvalue(), info


# --- Encryption and signatures ------------------------------------------------------------


@pytest.mark.parametrize("size", [0, 10, testcopy.CHUNK, testcopy.CHUNK * 2 + 17])
def test_round_trip(tmp_path, size):
    data = os.urandom(size)
    blob = _seal(data)
    assert data[:64] not in blob or size == 0
    plain, info = _open(tmp_path, blob)
    assert plain == data
    assert info["stamp"] == STAMP and info["release"] == "1.0.0"


def test_only_the_test_box_key_opens_it(tmp_path):
    blob = _seal(b"masked dump")
    with pytest.raises(testcopy.CopyError, match="another key"):
        _open(tmp_path, blob, seed=OTHER_SEED)


def test_a_copy_not_signed_by_production_is_refused_before_decrypting(tmp_path):
    blob = _seal(b"masked dump", prod_seed=OTHER_SEED)
    with pytest.raises(testcopy.CopyError, match="not signed"):
        _open(tmp_path, blob)


@pytest.mark.parametrize("where", ["header", "middle", "end", "cut"])
def test_a_changed_or_cut_copy_is_refused(tmp_path, where):
    blob = bytearray(_seal(os.urandom(testcopy.CHUNK + 100)))
    if where == "header":
        blob[12] ^= 1
    elif where == "middle":
        blob[len(blob) // 2] ^= 1
    elif where == "end":
        blob[-1] ^= 1
    else:
        blob = blob[: len(blob) - 200]
    with pytest.raises(testcopy.CopyError):
        _open(tmp_path, bytes(blob))


def test_public_keys_parse_and_bad_ones_are_refused():
    x, ed = testcopy.parse_box_public(testcopy.box_public(BOX_SEED))
    assert x and ed
    testcopy.parse_production_public(testcopy.production_public(PROD_SEED))
    for bad in ("", "hoatest1:abc", "hoaprod1:" + "A" * 43, "ssh-ed25519 AAAA"):
        with pytest.raises(testcopy.CopyError):
            testcopy.parse_box_public(bad)
    with pytest.raises(testcopy.CopyError):
        testcopy.parse_production_public(testcopy.box_public(BOX_SEED))
    # Different seeds, different keys; the public string never holds the seed.
    assert testcopy.box_public(BOX_SEED) != testcopy.box_public(OTHER_SEED)
    assert BOX_SEED not in testcopy.box_public(BOX_SEED)


# --- The heartbeat and the soak rule -------------------------------------------------------


def _beat(version="1.2.0", ran_hours=30, age_minutes=5, seed=BOX_SEED):
    now = timezone.now()
    return testcopy.make_heartbeat(
        seed,
        version=version,
        since=now - datetime.timedelta(hours=ran_hours),
        at=now - datetime.timedelta(minutes=age_minutes),
    )


def test_a_heartbeat_is_checked_with_the_test_box_key():
    box = testcopy.box_public(BOX_SEED)
    assert testcopy.read_heartbeat(_beat(), box)["version"] == "1.2.0"
    with pytest.raises(testcopy.CopyError, match="not signed"):
        testcopy.read_heartbeat(_beat(seed=OTHER_SEED), box)
    with pytest.raises(testcopy.CopyError, match="two hours"):
        testcopy.read_heartbeat(_beat(age_minutes=200), box)
    with pytest.raises(testcopy.CopyError):
        testcopy.read_heartbeat(b"{not json", box)


@pytest.fixture
def soak(settings, db):
    settings.BACKUP_S3_BUCKET = "test-bucket"
    settings.TEST_BOX_PUBLIC_KEY = testcopy.box_public(BOX_SEED)
    make_member(board=True)
    from community import services as community

    def hours(n):
        community.set_rule(
            key="releases.require_test_soak_hours",
            value=str(n),
            citation="Board decision (test)",
            actor=SYSTEM,  # loosening needs a second board member (D168 addendum); trusted set-up
        )

    hours(24)
    return hours


def test_the_soak_rule_is_off_by_default_or_without_a_test_box(settings, db):
    assert testcopy.soak_refusal("1.2.0", heartbeat=b"") == ""


def test_the_soak_rule_refuses_a_release_not_run_long_enough(soak):
    assert testcopy.soak_refusal("1.2.0", heartbeat=_beat(ran_hours=30)) == ""
    refusal = testcopy.soak_refusal("1.2.0", heartbeat=_beat(ran_hours=3))
    assert "3 of the 24 hours" in refusal
    assert "runs 1.1.0" in testcopy.soak_refusal("1.2.0", heartbeat=_beat(version="1.1.0"))
    assert "two hours" in testcopy.soak_refusal("1.2.0", heartbeat=_beat(age_minutes=500))
    assert "not signed" in testcopy.soak_refusal("1.2.0", heartbeat=_beat(seed=OTHER_SEED))
    soak(0)
    assert testcopy.soak_refusal("1.2.0", heartbeat=_beat(ran_hours=1)) == ""


def test_the_soak_rule_is_off_without_a_test_box_key(soak, settings):
    settings.TEST_BOX_PUBLIC_KEY = ""
    assert testcopy.soak_refusal("1.2.0", heartbeat=_beat(ran_hours=1)) == ""


def test_install_update_refuses_a_release_the_test_box_has_not_soaked(client, soak, monkeypatch):
    from audit.models import AuditEvent
    from core.models import UpdateStatus

    UpdateStatus.objects.create(pk=1, behind=2, latest_version="1.2.0", state="idle")
    monkeypatch.setattr(testcopy, "kept_heartbeat", lambda: _beat(ran_hours=3))
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    response = client.post(reverse("system_status"), {"action": "install_update"}, follow=True)
    shown = [str(m) for m in response.context["messages"]]
    assert any("of the 24 hours" in m for m in shown), shown
    assert UpdateStatus.objects.get(pk=1).state == "idle"
    assert AuditEvent.objects.filter(action="system.install_refused").exists()
    monkeypatch.setattr(testcopy, "kept_heartbeat", lambda: _beat(ran_hours=48))
    response = client.post(reverse("system_status"), {"action": "install_update"})
    # Soaked long enough: on to the release notes (D141), which then installs.
    assert response.status_code == 302
    assert response["Location"] == reverse("system_update_review")


def test_the_agent_check_command(soak, monkeypatch):
    from django.core.management import CommandError, call_command

    monkeypatch.setattr(testcopy, "kept_heartbeat", lambda: _beat(ran_hours=1))
    with pytest.raises(CommandError, match="hours"):
        call_command("release_soak_check", "--release", "1.2.0")
    monkeypatch.setattr(testcopy, "kept_heartbeat", lambda: _beat(ran_hours=99))
    call_command("release_soak_check", "--release", "1.2.0")


def test_the_test_box_writes_its_heartbeat(settings, db, monkeypatch):
    from core.models import TestCopyState

    put = {}

    class Client:
        def put_object(self, **kw):
            put.update(kw)

    monkeypatch.setattr(testcopy, "_client", lambda: Client())
    settings.ENVIRONMENT = "test"
    settings.TEST_COPY_SEED = BOX_SEED
    settings.BACKUP_S3_BUCKET = "test-bucket"
    result = testcopy.publish_keys_and_heartbeat()
    assert result["heartbeat"] is True
    assert put["Key"] == "test-copies/heartbeat.json"
    beat = testcopy.read_heartbeat(put["Body"], testcopy.box_public(BOX_SEED))
    assert beat["version"] == settings.APP_RELEASE
    state = TestCopyState.objects.get(pk=1)
    assert state.box_public_key == testcopy.box_public(BOX_SEED)
    assert BOX_SEED not in str(TestCopyState.objects.values().get(pk=1))


def test_the_web_server_judges_the_soak_by_the_report_the_worker_read(db, monkeypatch, settings):
    """Only the worker can read the bucket: it keeps the signed report, and the
    web server checks that. A report changed on the way is refused."""
    from core.models import TestCopyState

    monkeypatch.setattr(testcopy, "soak_hours", lambda: 24)
    settings.BACKUP_S3_BUCKET = "test-bucket"
    settings.TEST_BOX_PUBLIC_KEY = testcopy.box_public(BOX_SEED)
    assert "every 15 minutes" in testcopy.soak_refusal("1.2.0")

    class Client:
        def download_fileobj(self, bucket, key, out, Config=None):
            out.write(_beat(ran_hours=30))

    monkeypatch.setattr(testcopy, "_client", lambda: Client())
    assert testcopy.publish_keys_and_heartbeat()["read"] is True

    class Huge(Client):
        def download_fileobj(self, bucket, key, out, Config=None):
            for _ in range(3):
                out.write(b"x" * 2000)

    monkeypatch.setattr(testcopy, "_client", lambda: Huge())
    assert testcopy.publish_keys_and_heartbeat()["read"] is False  # the last one is kept

    def no_key():
        raise AssertionError("the web server has no key to the bucket")

    monkeypatch.setattr(testcopy, "_client", no_key)
    assert testcopy.soak_refusal("1.2.0") == ""
    kept = TestCopyState.objects.get(pk=1).box_heartbeat
    TestCopyState.objects.update(box_heartbeat=kept.replace("1.2.0", "1.3.0"))
    assert "not signed" in testcopy.soak_refusal("1.3.0")


# --- Who may start the tasks ---------------------------------------------------------------


def _fresh(user, age=0):
    from django.test import RequestFactory

    request = RequestFactory().post("/ops/tasks/test-box/")
    request.user = user
    request.session = {
        "account_authentication_methods": [
            {"method": "mfa", "type": "totp", "at": time.time() - age}
        ]
    }
    return request


def _with_mfa(user):
    from allauth.mfa.models import Authenticator

    Authenticator.objects.get_or_create(
        user=user, type=Authenticator.Type.TOTP, defaults={"data": {}}
    )
    return user


@pytest.fixture
def production(settings, db):
    settings.BACKUP_S3_BUCKET = "test-bucket"
    settings.TEST_BOX_PUBLIC_KEY = testcopy.box_public(BOX_SEED)
    settings.MASKCOPY_SIGNING_SEED = PROD_SEED
    testcopy.publish_keys_and_heartbeat()  # as the worker does every 15 minutes
    settings.MASKCOPY_SIGNING_SEED = ""  # the web server is never given it
    sysadmin = _with_mfa(make_member(roles=[Role.SYSADMIN]))
    board = _with_mfa(make_member(board=True))
    both = _with_mfa(make_member(board=True, roles=[Role.SYSADMIN]))
    return {"sysadmin": sysadmin, "board": board, "both": both}


def _ask(user, word="SEND", age=0):
    return testcopy_tasks.request_send(user, request=_fresh(user, age), confirmation=word)


def test_a_sysadmin_asks_and_another_board_member_approves(production):
    """D132 with the D136 approvals: the request waits; only a board member
    who did not ask starts it, in the requester's name."""
    from audit.models import AuditEvent
    from core import browser_ops

    task = _ask(production["sysadmin"])
    assert task.kind == HostTask.Kind.SEND_TEST_COPY
    assert task.state == HostTask.State.APPROVAL and task.approved_at is None
    assert host_tasks.current() is None  # nothing runs on the request alone
    task = browser_ops.decide(
        production["board"], task, "approve", request=_fresh(production["board"])
    )
    assert task.state == HostTask.State.REQUESTED
    assert task.requested_by == production["sysadmin"]
    assert AuditEvent.objects.filter(
        action="system.task_decided", metadata__kind="send_test_copy"
    ).exists()
    with pytest.raises(host_tasks.HostTaskRefused):
        browser_ops.decide(
            production["board"], task, "approve", request=_fresh(production["board"])
        )


def test_nobody_approves_their_own_request(production):
    from core import browser_ops

    task = _ask(production["both"])
    with pytest.raises(host_tasks.HostTaskRefused, match="another board member"):
        browser_ops.decide(production["both"], task, "approve", request=_fresh(production["both"]))
    task.refresh_from_db()
    assert task.state == HostTask.State.APPROVAL
    browser_ops.decide(production["both"], task, "cancel", request=_fresh(production["both"]))
    assert HostTaskDecision.objects.get().decision == "cancel"


def test_each_step_needs_its_role_and_the_word_but_no_fresh_check(production):
    """D168 (owner, 2026-12-01): the masked copy is routine; its second
    board member stays."""
    from django.core.exceptions import PermissionDenied

    from core import browser_ops

    with pytest.raises(PermissionDenied):
        _ask(production["board"])
    with pytest.raises(host_tasks.HostTaskRefused, match="SEND"):
        _ask(production["sysadmin"], word="send")
    task = _ask(production["sysadmin"])
    other_sysadmin = _with_mfa(make_member(roles=[Role.SYSADMIN]))
    with pytest.raises(PermissionDenied):
        browser_ops.decide(other_sysadmin, task, "approve", request=_fresh(other_sysadmin))
    with pytest.raises(host_tasks.HostTaskRefused, match="Only the person who asked"):
        browser_ops.decide(production["board"], task, "cancel", request=_fresh(production["board"]))


def test_the_send_task_cannot_be_started_directly(production):
    with pytest.raises(host_tasks.HostTaskRefused, match="its own page"):
        host_tasks.request_task(
            production["sysadmin"],
            HostTask.Kind.SEND_TEST_COPY,
            request=_fresh(production["sysadmin"]),
        )


def test_approval_checks_again_that_a_copy_can_be_sent(production, settings):
    from core import browser_ops

    task = _ask(production["sysadmin"])
    settings.TEST_BOX_PUBLIC_KEY = ""
    with pytest.raises(host_tasks.HostTaskRefused, match="public key"):
        browser_ops.decide(
            production["board"], task, "approve", request=_fresh(production["board"])
        )


def test_sending_needs_the_test_box_key_and_is_never_offered_on_the_test_box(production, settings):
    settings.TEST_BOX_PUBLIC_KEY = ""
    with pytest.raises(host_tasks.HostTaskRefused, match="public key"):
        _ask(production["sysadmin"])
    settings.ENVIRONMENT = "test"
    kinds = {s.kind for s in host_tasks.offered()}
    assert HostTask.Kind.SEND_TEST_COPY not in kinds
    assert HostTask.Kind.REFRESH_TEST_COPY in kinds
    with pytest.raises(host_tasks.HostTaskRefused, match="test box"):
        _ask(production["sysadmin"])


def test_the_refresh_is_for_a_sysadmin_on_the_test_box_with_the_word(production, settings):
    from django.core.exceptions import PermissionDenied

    admin = production["sysadmin"]
    with pytest.raises(host_tasks.HostTaskRefused, match="Only the test box"):
        testcopy_tasks.request_refresh(admin, request=_fresh(admin), confirmation="REFRESH")
    settings.ENVIRONMENT = "test"
    with pytest.raises(host_tasks.HostTaskRefused, match="test box's key is not here yet"):
        testcopy_tasks.request_refresh(admin, request=_fresh(admin), confirmation="REFRESH")
    from core.models import TestCopyState

    TestCopyState.objects.filter(pk=1).update(box_public_key=testcopy.box_public(BOX_SEED))
    settings.PRODUCTION_COPY_PUBLIC_KEY = testcopy.production_public(PROD_SEED)
    settings.TEST_EMAIL_INBOX = "operator@example.org"
    with pytest.raises(PermissionDenied):
        testcopy_tasks.request_refresh(
            production["board"], request=_fresh(production["board"]), confirmation="REFRESH"
        )
    with pytest.raises(host_tasks.HostTaskRefused, match="REFRESH"):
        testcopy_tasks.request_refresh(admin, request=_fresh(admin), confirmation="refresh")
    task = testcopy_tasks.request_refresh(admin, request=_fresh(admin), confirmation="REFRESH")
    assert task.kind == HostTask.Kind.REFRESH_TEST_COPY
    assert task.state == HostTask.State.REQUESTED  # changes nothing live: no second person


def test_the_page_is_for_the_board_and_sysadmins(client, production):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    assert client.get(reverse("test_copy")).status_code == 403
    client.force_login(production["board"])
    assert client.get(reverse("test_copy")).status_code == 200
    # No fresh second factor is asked (D168): the board member is refused
    # by the role instead (sysadmins request).
    response = client.post(reverse("test_copy"), {"action": "request", "confirm": "SEND"})
    assert response.status_code in (302, 403) and "reauthenticate" not in response.get(
        "Location", ""
    )
    assert not HostTask.objects.exists()


def test_the_page_flow_with_fresh_factors(client, production):
    admin, board = production["sysadmin"], production["board"]

    def fresh_login(user):
        client.force_login(user)
        session = client.session
        session["account_authentication_methods"] = [
            {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
        ]
        session.save()

    fresh_login(admin)
    client.post(reverse("test_copy"), {"action": "request", "confirm": "SEND"})
    task = HostTask.objects.get()
    assert task.state == HostTask.State.APPROVAL
    page = client.get(reverse("test_copy")).content.decode()
    assert 'data-testid="test-copy-waiting"' in page and "Open the request" in page
    fresh_login(board)
    page = client.get(reverse("test_copy")).content.decode()
    assert "Approve or refuse it" in page
    assert reverse("host_task_detail", args=[task.pk]) in page
    client.post(reverse("host_task_detail", args=[task.pk]), {"action": "approve"})
    task.refresh_from_db()
    assert task.state == HostTask.State.REQUESTED


def test_finishing_a_load_makes_one_operator_sysadmin_and_emails_the_link(settings, db):
    from accounts.models import Invitation
    from community.models import Person, RoleAssignment
    from core import tasks as core_tasks  # noqa: F401
    from core.models import TestCopyState
    from core.policy import is_sysadmin  # noqa: F401

    settings.ENVIRONMENT = "test"
    settings.TEST_EMAIL_INBOX = "operator@example.org"
    settings.TEST_COPY_SEED = BOX_SEED
    with mock.patch("accounts.services._enqueue_send") as enqueue:
        result = testcopy_tasks.finish_load(stamp=STAMP, release="1.0.0")
    from core.scoping import system_access

    with system_access("test"):
        person = Person.objects.get(pk=result["person_id"])
        assert person.email == "operator@example.org"
        assert RoleAssignment.objects.filter(person=person, role=Role.SYSADMIN).exists()
        assert Invitation.objects.filter(person=person).exists()
    assert enqueue.called
    state = TestCopyState.objects.get(pk=1)
    assert state.loaded_stamp == STAMP and state.box_public_key  # not production's empty one
    settings.ENVIRONMENT = "production"
    with pytest.raises(testcopy_tasks.TestCopyRefused):
        testcopy_tasks.finish_load(stamp=STAMP)


def test_the_page_on_the_test_box_offers_the_refresh(client, production, settings):
    settings.ENVIRONMENT = "test"
    client.force_login(production["sysadmin"])
    page = client.get(reverse("test_copy")).content.decode()
    assert "Refresh from production copy" in page and "Type REFRESH" in page
    assert "Ask for a masked copy" not in page
