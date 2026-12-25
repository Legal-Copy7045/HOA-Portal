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
    # D-SYSADMIN: the host security card is on the Host security area page.
    return client.get(reverse("sysadmin_area", args=["host"])).content.decode()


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
    assert reverse("sysadmin_area", args=["host"]) in hint and "installs it" in hint
    assert "Host security → Re-apply host security" in hint
    # The board sees the words without a link it cannot use.
    page = _page(client, make_member(board=True), states)
    if 'data-testid="host-hint"' in page:
        hint = page.split('data-testid="host-hint">', 1)[1].split("</div>", 1)[0]
        assert "<a " not in hint and "installs it" in hint


def test_the_agent_merges_its_report_and_keeps_its_start_time():
    agent = Path("infra/poc/portal-agent.sh").read_text()
    assert "SET host_security = :'hs'::jsonb" not in agent  # never replaced
    assert "SET host_security = host_security" in agent
    assert "|| :'hs'::jsonb" in agent


# --- EXP-003 (0.56.0 review): a value whose step keeps failing is shown as stale ---------


def _stamped(states, *, run_min=0, section_min=0, since_min=120, sections=None):
    """A report as the stamping agent writes it: run_at, reports_since and
    each section's stamp ``minutes`` ago."""
    from core import host_report

    out = dict(states, run_at=_since(run_min), reports_since=_since(since_min))
    for section in set(host_report.SECTION_OF.values()):
        out[section] = _since((sections or {}).get(section, section_min))
    return out


def test_a_value_from_a_step_that_keeps_failing_is_stale_not_on():
    # The agent ran a minute ago, but the firewall step last succeeded 30 minutes ago.
    states = _stamped(ALL_ON, run_min=1, section_min=1, sections={"egress_at": 30})
    row = _row(_host_security(states, now=NOW), "Outbound firewall")
    assert row[2] is False and row[1].startswith("stale") and "active" in row[1]
    assert "30 min" in row[1]
    # Kernel live patching too, when its part of the report is stale.
    states = _stamped(ALL_ON, run_min=1, section_min=1, sections={"patching_at": 45})
    row = _row(_host_security(states, now=NOW), "Kernel live patching")
    assert row[2] is False and row[1].startswith("stale")
    # Every section current: all on.
    rows = _host_security(_stamped(ALL_ON, run_min=1, section_min=1), now=NOW)
    assert all(ok is True for _, _, ok in rows)


def test_a_section_never_stamped_since_the_agent_began_stamping_goes_stale():
    states = _stamped(ALL_ON, run_min=1, section_min=1, since_min=30)
    del states["egress_at"]
    row = _row(_host_security(states, now=NOW), "Outbound firewall")
    assert row[2] is False and row[1].startswith("stale")
    # Shortly after the agent began stamping: not yet.
    states = _stamped(ALL_ON, run_min=1, section_min=1, since_min=2)
    del states["egress_at"]
    assert _row(_host_security(states, now=NOW), "Outbound firewall")[2] is True


def test_an_older_agent_without_stamps_is_read_as_before():
    rows = _host_security(dict(ALL_ON, reports_since=_since(60)), now=NOW)
    assert all(ok is True for _, _, ok in rows)


def test_all_stale_is_still_shown_not_hidden():
    states = _stamped(ALL_ON, run_min=1, section_min=40)
    rows = _host_security(states, now=NOW)
    assert rows and all(ok is False for _, _, ok in rows)


def test_the_status_page_says_stale(client):
    now = timezone.now()

    def ago(minutes):
        return str(int((now - datetime.timedelta(minutes=minutes)).timestamp()))

    states = dict(
        ALL_ON,
        run_at=ago(1),
        reports_since=ago(120),
        services_at=ago(1),
        patching_at=ago(1),
        tunnel_at=ago(1),
        orphans_at=ago(1),
        egress_at=ago(25),
    )
    page = _page(client, make_member(roles=[Role.SYSADMIN]), states)
    assert "Stale, not reported for 25 min: last reported active" in page
    assert "Needs attention" in page and "All on" not in page


def test_the_firewall_health_check_fails_on_a_stale_report():
    from core import health

    now = timezone.now()

    def ago(minutes):
        return str(int((now - datetime.timedelta(minutes=minutes)).timestamp()))

    states = dict(ALL_ON, run_at=ago(1), reports_since=ago(120), egress_at=ago(1))
    UpdateStatus.objects.update_or_create(
        pk=1, defaults={"host_security": states, "agent_seen_at": now}
    )
    assert health._egress_firewall()[0] is True
    states["egress_at"] = ago(30)
    UpdateStatus.objects.filter(pk=1).update(host_security=states)
    ok, words = health._egress_firewall()
    assert ok is False and "not been reported for 30 minutes" in words
    states.update(tunnel="running", tunnel_extra="", tunnel_at=ago(30))
    UpdateStatus.objects.filter(pk=1).update(host_security=states)
    assert health._tunnel_network()[0] is False


def test_the_agent_stamps_every_section_and_refreshes_reports_since():
    from core import host_report

    agent = Path("infra/poc/portal-agent.sh").read_text()
    updates = [
        block
        for block in agent.split("<<'SQL'")[1:]
        if "SET host_security" in block.split("\nSQL", 1)[0]
    ]
    assert len(updates) == 7  # + image guard and host software (D-TUNNEL-GUARD, D-UPDATES)
    for section in set(host_report.SECTION_OF.values()):
        assert f"'{section}', :'now'" in agent
    for block in updates:
        assert "_at', :'now'" in block.split("\nSQL", 1)[0]
    assert "'run_at', :'now'" in agent and 'RUN_AT="$(date +%s)"' in agent
    # reports_since starts again after the agent was stopped, else it is kept.
    assert "ELSE :'now' END" in agent and "- 300" in agent
