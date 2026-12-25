"""The Community setup wizard stays current as features are built (D61):
every governing rule group has its own step, every optional feature is on
the Features step with its description, and every server script that takes
a secret has a status line on the server step."""

from __future__ import annotations

import html
import re
from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse

from community import setup
from community.rules import REGISTRY
from community.tests.factories import LotFactory, make_member
from core import features

pytestmark = pytest.mark.django_db


@pytest.fixture
def board(client):
    user = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    client.force_login(user)
    return user


def _page(client, key) -> str:
    response = client.get(reverse("setup_step", args=[key]))
    assert response.status_code == 200, key
    return html.unescape(response.content.decode())


def test_every_rule_group_is_named_by_a_step():
    """No group may fall into the catch-all step silently: a new group in
    community/rules.py needs its step in community/setup.py."""
    assert setup.unmapped_groups() == set(), (
        "Add these rule groups to a step's groups in community/setup.py"
    )
    groups = {spec.group for spec in REGISTRY.values()}
    named = {g for s in setup.STEPS for g in s.groups}
    assert groups <= named
    # The catch-all lists its own groups explicitly too.
    catch = next(s for s in setup.STEPS if s.catch_all)
    assert catch.groups


def test_unmapped_groups_are_reported():
    from community.rules import DAYS, RuleSpec

    fake = {"x.y": RuleSpec("x.y", "A rule of a new group", DAYS, None, "Brand new")}
    assert setup.unmapped_groups(fake) == {"Brand new"}


def test_every_optional_feature_is_on_the_features_step(client, board):
    page = _page(client, "features")
    for f in features.FEATURES:
        assert f.description.strip(), f.key
        assert f'name="feature__{f.key}"' in page, f.key
        assert f.label in page, f.key
        assert f.description in page, f.key


def _secret_scripts_from_claude_md() -> list[str]:
    """The scripts CLAUDE.md's deployment section (moved to
    docs/claude/deployment.md, D90) lists as steps that take secrets typed by a
    person."""
    text = (Path(settings.BASE_DIR) / "docs" / "claude" / "deployment.md").read_text()
    section = text.split("## Deployment targets", 1)[1]
    line = next(ln for ln in section.splitlines() if "take secrets typed by a person" in ln)
    inside = line.split("take secrets typed by a person", 1)[1]
    scripts = re.findall(r"`([a-z0-9-]+\.sh)`", inside)
    assert scripts, "CLAUDE.md lists no secret-taking scripts"
    return scripts


def test_every_secret_taking_server_script_has_a_status_line(client, board):
    """Each secret-taking step (Stripe, SimpleFIN, USPS, bounce mailbox, SMTP2Go or Amazon SES,
    vendor key) has a status line on the server step, and none of them tells
    anyone to run a script (D117): the in-app way is Keys and connections."""
    page = _page(client, "server")
    assert _secret_scripts_from_claude_md()
    for title in (
        "Stripe",
        "Bank feed (SimpleFIN Bridge)",
        "USPS tracking",
        "Bounce mailbox",
        "Email provider (SMTP2Go or Amazon SES)",
        "Vendor document key",
    ):
        assert title in page, title
    assert "infra/poc" not in page and "sudo" not in page


def test_the_new_voting_rules_are_on_the_votes_step(client, board):
    # B4 (0.104.0): Votes and elections, split out of Meetings and voting.
    keys = {s.key for s in setup.rules_for("votes")}
    assert {"vote.min_open_days", "vote.allow_early_close", "vote.show_turnout_to_owners"} <= keys
    page = _page(client, "votes")
    assert "Shortest voting period" in page
    assert "close a formal vote or election before its deadline" in page
    assert "Show owners the turnout" in page


def test_every_service_key_is_on_a_step_with_its_state(client, board):
    """Keys and connections (D93): every service whose keys a sysadmin enters
    in the browser shows on the setup wizard as configured or not, on the
    server step and on the step it belongs to, never with a field to type a
    key or a value."""
    from core import credentials

    mapped = {k for keys in setup.KEY_SERVICES.values() for k in keys}
    # A bank connection's own key entry (D148) shows in its connection's
    # "Bank connections" row on the Banking (payments) and server steps.
    bank = set(setup.bank_connection_entries())
    assert bank and not (bank & mapped)
    assert mapped | bank == set(credentials.BY_KEY), "Map every service in community/setup.py"
    assert set(setup.KEY_SERVICES["server"]) | bank == set(credentials.BY_KEY)
    for step_key in setup.BANK_CONNECTION_STEPS:
        page = _page(client, step_key)
        assert 'data-key-service="bank_connections"' in page, step_key
    for step_key, services in setup.KEY_SERVICES.items():
        assert step_key in setup.BY_KEY, step_key
        page = _page(client, step_key)
        assert 'data-testid="setup-keys"' in page, step_key
        for key in services:
            assert f'data-key-service="{key}"' in page, (step_key, key)
            assert credentials.BY_KEY[key].label in page
        assert "Keys and connections" in page
        assert 'type="password"' not in page


def test_the_server_step_shows_the_outbound_firewall(client, board):
    """D101: the outbound firewall is part of host security; the server step
    says what it allows and whether the VM agent reports it on."""
    import datetime

    from django.utils import timezone

    from core.models import UpdateStatus

    page = _page(client, "server")
    assert 'data-testid="setup-egress"' in page and "Not reported yet" in page
    UpdateStatus.objects.create(
        pk=1,
        host_security={"egress": "missing", "egress_networks": "2"},
        agent_seen_at=timezone.now() - datetime.timedelta(minutes=1),
    )
    page = _page(client, "server")
    assert "rules are not in place" in page and "Re-apply host security" in page
    UpdateStatus.objects.filter(pk=1).update(
        host_security={"egress": "active", "egress_networks": "2"}
    )
    assert "On for 2 portal network(s)" in _page(client, "server")


def test_the_board_permissions_wait_is_on_the_offices_step(client, board):
    """D170: the fallback wait is a governing rule on the Board offices step
    (B4, 0.104.0), which links to Board permissions."""
    keys = {s.key for s in setup.rules_for("offices")}
    assert "board.permission_fallback_days" in keys
    page = _page(client, "offices")
    assert "before any board member may act" in page
    assert reverse("board_permissions") in page


def test_the_security_level_and_setup_mode_are_on_a_step(client, board):
    """D111/D112: the security level is chosen on its own step, which also
    shows initial setup mode; saving the step with a higher level raises it."""
    from core import security_level

    assert "security" in setup.WORK_STEPS
    page = _page(client, "security")
    assert 'data-testid="setup-security-level"' in page
    assert 'data-testid="setup-mode-status"' in page
    for name in ("High", "Medium", "Low"):
        assert name in page
    response = client.post(reverse("setup_step", args=["security"]), {"level": "high"})
    assert response.status_code == 302
    assert security_level.current() == "high"
    assert setup.step_states(setup.current_run()).get("security") == "completed"


def test_the_sole_board_member_rule_is_on_the_security_step(client, board):
    """D177: the Security step explains the sole board member rule and links
    to the list of steps done alone."""
    page = _page(client, "security")
    assert 'data-testid="setup-sole-board"' in page
    assert "only one person holds a board seat" in page
    assert reverse("sole_board") in page


def test_the_time_zone_logo_and_retention_choice_are_in_the_wizard(client, board):
    """D125-D127: the community's time zone (a searchable list), the logo and
    the keep-everything-forever choice each have a place in the wizard."""
    page = _page(client, "community")
    assert 'name="time_zone"' in page and '<datalist id="time_zone-zones">' in page
    assert "America/New_York" in page and "Asia/Tokyo" in page
    # Saving the step with another zone changes it (audited) and warns.
    response = client.post(
        reverse("setup_step", args=["community"]),
        {
            "legal_name": "Oak Creek Farms HOA",
            "fiscal_year_start_month": "1",
            "time_zone": "America/Chicago",
        },
        follow=True,
    )
    assert "The time zone changed from America/New_York to America/Chicago" in html.unescape(
        response.content.decode()
    )
    branding_page = _page(client, "branding")
    assert 'data-testid="setup-logo-state"' in branding_page and "Default" in branding_page
    records = _page(client, "records")
    assert "records.keep_forever" in records
    assert "Keep everything forever (no disposal)" in records
    assert "Follow the retention schedule" in records
    assert "Keep every record forever" in records
    # W-9s keep their own period: the help text says so.
    assert "does not apply to W-9s" in records or "W-9" in _page(client, "vendors")


def test_the_reporting_basis_is_on_the_books_step(client, board):
    """D138: the official reporting basis (accrual by default), per fiscal
    year with its citation, is shown on the Books and close step with a link
    to the page where two board members change it (never a rule box here)."""
    page = _page(client, "books")
    assert 'data-testid="setup-reporting-basis"' in page
    assert "Accrual basis" in page and "D138" in page
    assert reverse("books_basis") in page
    assert "next fiscal year only" in page
    keys = {s.key for s in setup.rules_for("books")}
    assert not any("basis" in k for k in keys)


def test_starting_the_books_from_history_is_on_the_history_step(client, board):
    """Owner, 2026-11-29: the Bring in history step links to Start the books
    where the history ends (board only, a fresh second factor on the page)."""
    page = _page(client, "history")
    assert reverse("books_start_from_history") in page
    assert "Start the books where the history ends" in page


def test_the_server_step_shows_the_environment(client, board, settings):
    """D132: production or the test box, and what the test box redirects."""
    page = _page(client, "server")
    assert 'data-testid="setup-environment"' in page and "Production" in page
    settings.ENVIRONMENT = "test"
    settings.TEST_EMAIL_INBOX = ""
    page = _page(client, "server")
    assert "This is the test box" in page and "TEST_EMAIL_INBOX is not set" in page
    # The test phone (owner 2026-12-08): set on Test site and demo (D-SYSADMIN).
    settings.TEST_SMS_NUMBER = ""
    page = _page(client, "server")
    assert "the test phone (not set" in page and "System administration, Test site and demo" in page
    settings.TEST_SMS_NUMBER = "+15555550142"
    page = _page(client, "server")
    assert "(set, ends 0142)" in page and "+15555550142" not in page


def test_the_server_step_shows_the_portal_address(client, board, settings):
    """0.119.0 (owner 2026-12-16, production on the apex): the address emailed links
    use, the other hosts it still answers at, and who moves it (no script named, D117)."""
    settings.PORTAL_BASE_URL = "https://example.org"
    settings.ALLOWED_HOSTS = ["example.org", "prod.example.org", "testserver"]
    page = _page(client, "server")
    assert 'data-testid="setup-address"' in page
    assert "Emailed links point at https://example.org." in page
    assert "also answers at prod.example.org, testserver" in page
    assert "guided address change" in page and "passkeys made on the old address" in page
    assert ".sh" not in page.split('data-testid="setup-address"', 1)[1].split("</li>", 1)[0]


def test_the_arc_step_lists_the_permit_rules(client, board):
    """0.73.0: the township permit rule per kind of project is set on ARC
    request types; the Architectural review step links to it and says so."""
    page = _page(client, "arc")
    assert "Township permit rules by type of project" in page
    assert reverse("arc_project_types") in page
    assert "needed above a size" in page


def test_the_inbox_speed_settings_are_on_the_inbox_step(client, board):
    """0.74.0: filing rules, saved replies, age colors (the records response
    time) and the daily Inbox email are named on the Association inbox step,
    which links to the Community settings section that keeps them."""
    page = _page(client, "inbox")
    for words in (
        "filing rules",
        "saved replies",
        "records response time",
        "daily Inbox email",
        "turns it off for their own login",
        "Community settings (Association inbox)",
    ):
        assert words in page, words


def test_reading_emailed_documents_is_on_the_inbox_step(client, board):
    """D-EMAIL-DOC: the switch beside each topic address, and that it is off."""
    page = _page(client, "inbox")
    for words in ("Read documents", "invoices@", "Google Gemini", "off until the board"):
        assert words in page, words


def test_the_mail_hold_is_on_the_notices_step(client, board):
    """D173: the pre-launch message hold is a setting, so the Setup guide links
    to it on the notices step (its state also shows on the Review step on
    the production stage, comms/tests/test_mailhold.py)."""
    links = {name for _label, name, _perm in setup.BY_KEY["notices"].links}
    assert "mail_hold" in links
    assert reverse("mail_hold") in _page(client, "notices")


def test_approval_rules_are_on_the_security_step(client, board):
    """D181: every approval rule is a setting, so the Setup guide's security
    step names the Approval rules page and links to it."""
    links = {name for _label, name, _perm in setup.BY_KEY["security"].links}
    assert "approval_rules" in links
    page = _page(client, "security")
    assert reverse("approval_rules") in page
    assert "Approval rules" in page
    assert 'data-testid="setup-approval-rules"' in page


def test_the_color_schemes_and_the_site_default_are_in_the_wizard(client, board):
    """D182: the Branding step names the personal choice and each site's
    default scheme (no script or command, D117)."""
    page = _page(client, "branding")
    assert "My profile, Appearance" in page
    assert "Oak Green on the live portal" in page and "Creek Blue" in page
    assert "Site color scheme" in page
    assert "sudo" not in page and "infra/poc" not in page


def test_the_production_switch_is_on_the_server_step(client, settings):
    """D178: a POC install is made the production site from Server tasks;
    the server step shows the stage and, for a sysadmin, links there (no
    script or command named, D117)."""
    from community.models import Role

    settings.DEPLOYMENT_STAGE = "poc"
    settings.ENVIRONMENT = "production"
    client.force_login(make_member(board=True, roles=[Role.SYSADMIN]))
    page = _page(client, "server")
    assert 'data-testid="setup-production"' in page and "Development site" in page
    assert reverse("make_production") in page
    assert "make-production" not in page.replace(reverse("make_production"), "")
    settings.DEPLOYMENT_STAGE = "production"
    page = _page(client, "server")
    assert "This is the production site" in page
