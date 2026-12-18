"""Server tasks -> Start a new records integrity run (0.88.0, after 0.86.0's
community 0046 dropped two sealed columns of contact history).

A sysadmin with a fresh check types RESTART and a reason; a board member
approves per the Approval rules page (server.guarded_task); the board and
the sysadmins are emailed with the reason, which never reaches the audit log
or the server; the agent runs one fixed command. System status's Records
integrity card says a mismatch is the expected schema change only when every
problem is a known dropped column, and links to the task. Fictional data."""

from __future__ import annotations

from unittest import mock

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import make_member
from core import browser_ops, guarded_tasks, host_tasks
from core.host_tasks import HostTaskRefused
from core.models import ChainVerification, HostTask, UpdateStatus
from core.tests.ops_pages import ops_page
from core.tests.test_make_production import _fresh_client, fresh_request

pytestmark = pytest.mark.django_db

Kind = HostTask.Kind
KIND = Kind.RESTART_RECORD_CHAIN
EXPECTED = (
    "community_historicalcontactprofile: 2 sealed column(s) no longer exist; its records cannot "
    "be checked (a schema change needs a new chain run)"
)


@pytest.fixture
def admin():
    UpdateStatus.objects.update_or_create(pk=1, defaults={"agent_seen_at": timezone.now()})
    return make_member(roles=[Role.SYSADMIN], email="sys.admin@example.org")


@pytest.fixture
def board():
    first = make_member(board=True, email="board.one@example.org")
    make_member(board=True, email="board.two@example.org")
    return first


def _mismatch(*problems, later=0):
    import datetime

    return ChainVerification.objects.create(
        ran_at=timezone.now() + datetime.timedelta(minutes=later),
        ok=False,
        problems=list(problems),
        chains=1,
        rows=1,
    )


def test_a_fresh_sysadmin_task_with_a_word_a_reason_and_the_boards_rule():
    spec = guarded_tasks.GUARDED[KIND]
    assert spec.fresh and spec.approval and spec.reason and spec.word == "RESTART"
    assert guarded_tasks.page_for(KIND) == "server_secret"
    assert KIND in host_tasks.BY_KIND


def test_the_page_asks_for_a_fresh_check_and_offers_the_reason(client, admin, board):
    client.force_login(admin)
    url = reverse("server_secret", args=[KIND])
    assert client.get(url).status_code != 200  # the fresh check first
    _fresh_client(client, admin)
    page = client.get(url).content.decode()
    assert 'data-testid="task-reason"' in page and "Type RESTART to confirm" in page
    assert "manage.py" not in page and ".sh" not in page  # D117: no script named
    owner = make_member(lots=[])
    client.force_login(owner)
    assert client.get(url).status_code in (403, 404)


def test_a_reason_is_required_and_reaches_the_board_and_sysadmins_not_the_audit(admin, board):
    with pytest.raises(HostTaskRefused, match="Say why"):
        browser_ops.request(admin, KIND, request=fresh_request(admin), confirmation="RESTART")
    with pytest.raises(HostTaskRefused):
        browser_ops.request(
            admin, KIND, request=fresh_request(admin), confirmation="restart", reason="x" * 20
        )
    mail.outbox.clear()
    with mock.patch("comms.notify.mail_board") as told:
        task = browser_ops.request(
            admin,
            KIND,
            request=fresh_request(admin),
            confirmation="RESTART",
            reason="schema change in 0.86.0",
        )
    assert task.kind == KIND and task.reason == "schema change in 0.86.0"
    assert task.state == HostTask.State.APPROVAL  # a board member approves (the rule)
    assert "schema change in 0.86.0" in told.call_args.kwargs["body"]
    to_sysadmins = [m for m in mail.outbox if m.to == ["sys.admin@example.org"]]
    assert to_sysadmins and "schema change in 0.86.0" in to_sysadmins[0].body
    event = AuditEvent.objects.get(action="system.task_requested")
    assert event.metadata["kind"] == KIND and event.metadata["reason_chars"] == 23
    assert "schema change" not in str(event.metadata)


def test_the_page_request_saves_the_reason(client, admin, board):
    _fresh_client(client, admin)
    with mock.patch("comms.notify.mail_board"):
        response = client.post(
            reverse("server_secret", args=[KIND]),
            {"confirm": "RESTART", "reason": "schema change in 0.86.0"},
        )
    task = HostTask.objects.get(kind=KIND)
    assert response.status_code == 302 and response["Location"] == reverse(
        "host_task_detail", args=[task.pk]
    )
    assert task.reason == "schema change in 0.86.0"


def test_the_card_names_a_known_schema_change_and_links_to_the_task(client, admin):
    _mismatch(EXPECTED)
    client.force_login(admin)
    page = ops_page(client, "system_status").content.decode()
    assert 'data-testid="chain-expected"' in page and "0.86.0" in page
    assert reverse("server_secret", args=[KIND]) in page
    assert "No records were changed" in page


def test_any_other_problem_is_never_called_expected(client, admin):
    _mismatch(EXPECTED, "community_historicalperson: step 3 does not follow from step 2")
    client.force_login(admin)
    page = ops_page(client, "system_status").content.decode()
    assert 'data-testid="chain-expected"' not in page
    _mismatch(EXPECTED.replace("historicalcontactprofile", "historicalperson"), later=1)
    page = ops_page(client, "system_status").content.decode()
    assert 'data-testid="chain-expected"' not in page


def test_the_agent_runs_one_fixed_command():
    from pathlib import Path

    text = Path("infra/poc/host-tasks.sh").read_text()
    case = text.split("    restart_record_chain)", 1)[1].split(";;", 1)[0]
    assert "TASK_NEEDS_APPROVAL=1" in case
    assert "exec -T worker python manage.py start_record_chain --reason restart" in case
    assert "reason" not in case.replace("--reason restart", "")
