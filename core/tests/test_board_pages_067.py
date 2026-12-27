"""0.67.0 walkthrough fixes for board and system pages that said the wrong
thing: the sysadmin dashboard's failing checks (impact and one fix), Server
tasks, Back up now and the disaster recovery test while the server's agent is
silent, no internal names on the Security level and Keys and connections
pages, the "Confirm it's you" heading for server secrets, and the meeting page
keeping Board Mode (WD-BOARD-004/012/022/026, WP-BOARD-008/009/010)."""

from __future__ import annotations

import datetime
import re
from pathlib import Path

import pytest
from django.conf import settings as django_settings
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import dashboard, navigation, security_level
from core.models import UpdateStatus
from core.tests.ops_pages import ops_page

pytestmark = pytest.mark.django_db


@pytest.fixture
def sysadmin():
    return make_member(roles=[Role.SYSADMIN])


def _page(client, user, url):
    client.force_login(user)
    response = client.get(url)
    assert response.status_code == 200, url
    return response.content.decode().replace("&#x27;", "'")


# --- The sysadmin dashboard: one sentence of impact and one fix ----------------------------


def test_each_failing_check_says_what_it_affects_and_one_fix(client, sysadmin):
    html = _page(client, sysadmin, reverse("home"))
    assert 'data-testid="failing-checks"' in html
    assert 'data-testid="check-impact"' in html
    # No menu path printed beside a button.
    assert "Admin →" not in html and "Admin -&gt;" not in html and "Admin ->" not in html
    for key in ("backups", "worker", "signatures", "email", "payments"):
        assert dashboard.CHECK_IMPACT[key].endswith(".")


def test_agent_fixes_point_to_repair_while_the_agent_is_silent():
    assert dashboard.check_action("backups", agent_ok=True)["url"] == reverse("backup_now")
    for key in ("backups", "worker", "dr_test", "reboot_required"):
        assert dashboard.check_action(key, agent_ok=False)["url"] == reverse("system_repair")
    # A fix that does not need the agent is unchanged.
    assert dashboard.check_action("email", agent_ok=False)["url"] == reverse("keys_connections")


def test_backup_health_detail_names_no_menu_path():
    from core import health

    ok, detail = health._backups()
    assert not ok and detail == "No backup has run yet"


# --- Server tasks, Back up now and the DR test while the agent is silent --------------------


def test_server_tasks_turns_start_off_and_offers_the_one_fix(client, sysadmin):
    UpdateStatus.objects.create(
        pk=1,
        agent_seen_at=timezone.now() - datetime.timedelta(minutes=30),
        watchdog_seen_at=timezone.now(),
    )
    # D-SYSADMIN: the tasks are on the area pages; each shows the notice once.
    backups = _page(client, sysadmin, reverse("sysadmin_area", args=["backups"]))
    assert backups.count('data-testid="agent-down"') == 1
    assert 'data-testid="backup-now-off"' in backups
    assert 'data-testid="backup-now-link"' not in backups
    html = _page(client, sysadmin, reverse("sysadmin_area", args=["health"]))
    assert html.count('data-testid="agent-down"') == 1
    assert "Repair the update agent" in html
    assert f'action="{reverse("system_repair")}"' in html
    assert 'data-testid="task-start-off"' in html
    tasks = html.split('id="task-list"')[1].split("Send a test email")[0]
    assert 'name="kind"' not in tasks and ">Set up<" not in tasks


def test_the_board_sees_the_notice_without_a_repair_button(client):
    board = make_member(board=True, lots=[LotFactory()])
    client.force_login(board)
    response = ops_page(client, "server_tasks")
    assert response.status_code == 200  # the board reads the history (system.view_tasks)
    html = response.content.decode()
    assert 'data-testid="agent-down"' in html
    assert 'data-testid="agent-fix"' not in html
    assert "A sysadmin repairs it" in html
    assert 'data-testid="task-start-off"' not in html  # no Start for the board at all


def test_back_up_now_is_off_while_the_agent_is_silent(client, sysadmin):
    html = _page(client, sysadmin, reverse("backup_now"))
    assert 'data-testid="agent-down"' in html and 'data-testid="backup-now-off"' in html
    form = html.split('data-testid="backup-now-form"')[1].split("</form>")[0]
    assert "disabled" in form


def test_dr_test_offers_no_run_form_when_it_cannot_run(client, sysadmin, settings):
    settings.BACKUP_S3_BUCKET = ""
    html = _page(client, sysadmin, reverse("dr_test"))
    assert 'data-testid="dr-problem"' in html
    assert 'data-testid="dr-run-form"' not in html and "Run the test" not in html
    assert reverse("keys_service", args=["offsite_backup"]) in html


def test_dr_test_and_back_up_now_stay_sysadmin_only(client):
    for user in (
        make_member(board=True, lots=[LotFactory()]),
        make_member(roles=[Role.MANAGER]),
        make_member(lots=[LotFactory()]),
    ):
        client.force_login(user)
        assert client.get(reverse("dr_test")).status_code == 403
        assert client.get(reverse("backup_now")).status_code == 403


# --- No internal names on pages -----------------------------------------------------------

CODE_NAME = re.compile(
    r"\b(core|community|ledger|accounts|governance|operations|documents|comms|payments)"
    r"\.[a-z_]+\b"
)
DECISION = re.compile(r"\bD(\d{2,3}|-[A-Z]+)\b")


def test_security_level_lines_carry_no_code_names_or_decision_numbers():
    from core import approval_rules

    shown = [approval_rules.OWN_MATTER]
    for e in approval_rules.REGISTRY.values():
        shown += [e.name, e.guards, e.note]
    for line in shown + list(security_level.UNCHANGED):
        assert not CODE_NAME.search(line), line
        assert not DECISION.search(line), line
    # The legal citation people use stays.
    assert any("Declaration section 8.6" in line for line in security_level.UNCHANGED)


def test_security_level_page_shows_plain_words(client):
    board = make_member(board=True, lots=[LotFactory()])
    html = _page(client, board, reverse("security_level"))
    rules = html.split('data-testid="approval-rules-summary"')[1].split("</section>")[0]
    assert not CODE_NAME.search(rules) and not DECISION.search(rules)
    assert "Approval rules" in rules and "their own matter" in rules


def _visible(text: str) -> str:
    text = re.sub(r"\{#.*?#\}", "", text, flags=re.S)
    text = re.sub(r"\{% comment %\}.*?\{% endcomment %\}", "", text, flags=re.S)
    text = re.sub(r"\{%.*?%\}|\{\{.*?\}\}", "", text, flags=re.S)
    return re.sub(r"<[^>]*>", "", text)


def test_no_template_shows_a_decision_number_or_a_code_path():
    root = Path(django_settings.BASE_DIR) / "templates"
    found = []
    for path in root.rglob("*.html"):
        shown = _visible(path.read_text())
        found += [f"{path.name}: {m.group(0)}" for m in DECISION.finditer(shown)]
        found += [f"{path.name}: {m.group(0)}" for m in CODE_NAME.finditer(shown)]
    assert found == []


def test_keys_page_keeps_variable_names_behind_details(client, sysadmin, settings):
    settings.CREDENTIALS_KEK = settings.CREDENTIALS_WEB_KEK = ""
    html = _page(client, sysadmin, reverse("keys_connections"))
    banner = html.split('data-testid="keys-kek-missing"')[1].split("</details>")[0]
    shown, details = banner.split("<details>")
    assert "CREDENTIALS_WEB_KEK" not in shown and "CREDENTIALS_WEB_KEK" in details
    assert f'href="{reverse("system_restart")}"' in shown
    for words in ("D-KEYS", "D136", "D93", "security review E3"):
        assert words not in html, words


def test_keys_page_gives_the_email_method_one_status(client, sysadmin, settings):
    settings.EMAIL_PROVIDER = "smtp"
    html = _page(client, sysadmin, reverse("keys_connections"))
    statuses = html.count('data-testid="email-sending"') + html.count(
        'data-testid="email-not-ready"'
    )
    assert statuses == 1
    if 'data-testid="email-not-ready"' in html:
        assert "Sending email" not in html


# --- "Confirm it's you" names the change -------------------------------------------------


def test_confirm_its_you_names_the_server_secret_change(client, sysadmin):
    client.force_login(sysadmin)
    response = client.get(reverse("server_secret", args=["rotate_db_password"]))
    assert response.status_code == 302
    html = client.get(response["Location"]).content.decode().replace("&#x27;", "'")
    assert "Rotate the database passwords: confirm it's you" in html
    assert 'data-testid="reauth-then"' in html and "Nothing changes until" in html


# --- The meeting page keeps the mode (WD-BOARD-022) ---------------------------------------


def test_meeting_page_keeps_board_mode_for_a_board_member():
    assert navigation.side_of("meeting_detail", {}.get, "/meetings/3/", None) is None
    assert navigation.side_of("meeting_packet", {}.get, "/meetings/3/packet/", None) is None
    # The owners' list of meetings is still the homeowner side.
    assert navigation.side_of("meetings", {}.get, "/meetings/", None) == navigation.HOME_MODE


def test_the_base_calendar_is_a_board_page():
    """It marks the Calendar entry current, which owners have too, and so switched a
    board member to Homeowner Mode on every visit."""
    page = navigation.side_of("base_calendar", {}.get, "/board/base-calendar/", None)
    assert page == navigation.BOARD_MODE
    assert navigation.side_of("calendar", {}.get, "/calendar/", None) == navigation.HOME_MODE
