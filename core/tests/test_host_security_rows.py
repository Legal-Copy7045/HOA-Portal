"""System status, Host security (owner reports 2026-12-01): one "Kernel live
patching" row for Ubuntu Pro and the Livepatch service, a value missing from
the agent's latest report shown as waiting (neutral) rather than a problem,
and the Re-apply host security hint (a page, never a command, D117) only for
a real problem."""

from __future__ import annotations

import datetime
from pathlib import Path

import pytest
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import make_member
from core.models import UpdateStatus
from core.views import HOST_WAITING, _host_security

pytestmark = pytest.mark.django_db
NOW = datetime.datetime(2026, 12, 1, 12, 0, tzinfo=datetime.UTC)
ALL_ON = {
    "updates": "active",
    "livepatch": "active",
    "auditd": "active",
    "integrity": "active",
    "falco": "active",
    "alerts": "active",
    "egress": "active",
    "pro": "attached",
    "livepatch_state": "enabled",
}


def _since(minutes):
    return str(int((NOW - datetime.timedelta(minutes=minutes)).timestamp()))


def _row(rows, label):
    return next(r for r in rows if r[0] == label)


def test_one_kernel_live_patching_row_with_the_combined_state():
    rows = _host_security(dict(ALL_ON, reports_since=_since(60)), now=NOW)
    labels = [r[0] for r in rows]
    assert labels.count("Kernel live patching") == 1 and "Livepatch" not in labels
    assert _row(rows, "Kernel live patching") == ("Kernel live patching", "on", True)
    rows = _host_security(dict(ALL_ON, livepatch_state="disabled"), now=NOW)
    assert _row(rows, "Kernel live patching") == ("Kernel live patching", "off", False)
    rows = _host_security(dict(ALL_ON, pro="not-attached"), now=NOW)
    assert _row(rows, "Kernel live patching")[1:] == ("not attached", False)


def test_livepatch_running_without_a_pro_report():
    states = {k: v for k, v in ALL_ON.items() if k not in ("pro", "livepatch_state")}
    # Just missing from the latest report: waiting, neutral.
    rows = _host_security(dict(states, reports_since=_since(2)), now=NOW)
    assert _row(rows, "Kernel live patching")[1:] == (HOST_WAITING, None)
    # Still missing after ten minutes of reports: the combined words.
    rows = _host_security(dict(states, reports_since=_since(30)), now=NOW)
    assert _row(rows, "Kernel live patching")[1:] == (
        "Livepatch running, Ubuntu Pro status not reported yet — re-apply host security",
        False,
    )


def test_a_missing_value_waits_and_a_reported_one_needs_attention():
    states = {k: v for k, v in ALL_ON.items() if k != "egress"}
    rows = _host_security(dict(states, reports_since=_since(1)), now=NOW)
    assert _row(rows, "Outbound firewall") == ("Outbound firewall", HOST_WAITING, None)
    # Missing from the agent's report for more than ten minutes.
    rows = _host_security(dict(states, reports_since=_since(11)), now=NOW)
    assert _row(rows, "Outbound firewall") == ("Outbound firewall", "not reported", False)
    # Reported inactive: a problem at once.
    rows = _host_security(dict(ALL_ON, alerts="inactive", reports_since=_since(1)), now=NOW)
    assert _row(rows, "Alert emails") == ("Alert emails", "inactive", False)
    rows = _host_security(dict(ALL_ON, egress="absent"), now=NOW)
    assert _row(rows, "Outbound firewall") == ("Outbound firewall", "not installed", False)


def _page(client, user, states):
    UpdateStatus.objects.update_or_create(
        pk=1, defaults={"host_security": states, "agent_seen_at": timezone.now()}
    )
    client.force_login(user)
    return client.get(reverse("system_status")).content.decode()


def _recent():
    return str(int(timezone.now().timestamp()) - 60)


def test_the_status_page_shows_a_partial_report_as_waiting(client):
    states = {k: v for k, v in ALL_ON.items() if k not in ("egress", "pro", "livepatch_state")}
    page = _page(client, make_member(roles=[Role.SYSADMIN]), dict(states, reports_since=_recent()))
    assert page.count("Kernel live patching") == 1
    assert 'data-testid="host-waiting"' in page and HOST_WAITING.replace("'", "&#x27;") in page
    assert "Needs attention" not in page and "Not installed" not in page
    assert 'data-testid="host-hint"' not in page


def test_the_firewall_hint_links_server_tasks_for_a_sysadmin(client):
    states = dict(ALL_ON, egress="absent", reports_since=_recent())
    page = _page(client, make_member(roles=[Role.SYSADMIN]), states)
    assert "Needs attention" in page and "Not installed" in page
    hint = page.split('data-testid="host-hint">', 1)[1].split("</div>", 1)[0]
    assert reverse("server_tasks") in hint and "installs it" in hint
    assert "Server tasks → Re-apply host security" in hint
    # The board sees the words without a link it cannot use.
    page = _page(client, make_member(board=True), states)
    if 'data-testid="host-hint"' in page:
        hint = page.split('data-testid="host-hint">', 1)[1].split("</div>", 1)[0]
        assert "<a " not in hint and "installs it" in hint


def test_the_agent_merges_its_report_and_keeps_its_start_time():
    agent = Path("infra/poc/portal-agent.sh").read_text()
    assert "SET host_security = :'hs'::jsonb" not in agent  # never replaced
    assert "jsonb_build_object('reports_since'" in agent
    assert "|| host_security || :'hs'::jsonb" in agent
