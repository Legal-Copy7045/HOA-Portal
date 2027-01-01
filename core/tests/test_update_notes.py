"""D141: the release notes are reviewed before an update is installed.

The agent records each newer tag's CHANGELOG.md section (infra/poc/
release_notes.py, tested here against a throwaway git repository: no
network); the portal only reads and escapes it, shows it on a review page
and installs only after the box is ticked."""

import importlib.util
import json
import shutil
import subprocess  # nosec B404
import sys
from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import make_member
from core import update_notes
from core.models import UpdateStatus
from core.tests.ops_pages import ops_page

_spec = importlib.util.spec_from_file_location(
    "agent_release_notes", Path("infra/poc/release_notes.py")
)
agent = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(agent)

GIT = shutil.which("git")
URL = "https://github.com/example-org/example-portal/releases"

CHANGELOG_TEMPLATE = """# Changelog

Intro text.

{sections}
"""


def _changelog(*versions):
    sections = "\n".join(
        f"## {v} — 2026-0{i + 1}-15\n\nGroup {v}\n- First change of {v}\n  continued here.\n"
        f"- Second change of {v}\n"
        + ("- Action needed: run the new server script\n" if v.endswith(".2.0") else "")
        for i, v in enumerate(versions)
    )
    return CHANGELOG_TEMPLATE.format(sections=sections)


def _rec(version, notes="- Something changed", date="2026-12-01"):
    return {"version": version, "date": date, "notes": notes}


def _next_versions():
    major, minor, _patch = (int(p) for p in settings.APP_RELEASE.split("."))
    return [f"{major}.{minor + n}.0" for n in (1, 2, 3)]


@pytest.fixture
def admin(client):
    user = make_member(roles=[Role.SYSADMIN])
    client.force_login(user)
    return user


def _status(releases="default", latest=None, **kw):
    v1, v2, v3 = _next_versions()
    if releases == "default":
        releases = [_rec(v3, "Group\n- Third"), _rec(v2, "- Second"), _rec(v1, "- First")]
    return UpdateStatus.objects.update_or_create(
        pk=1,
        defaults={
            "behind": 3,
            "latest_version": latest or v3,
            "latest_commit": "bbb2222",
            "release_notes": releases,
            "releases_url": URL,
            "agent_seen_at": timezone.now(),
            "checked_at": timezone.now(),
            **kw,
        },
    )[0]


def _review(client, **post):
    return client.post(reverse("system_update_review"), post)


# --- the agent: one CHANGELOG section per tag, no network ---------------------


def test_section_cuts_one_versions_text_like_the_github_release_body():
    text = _changelog("0.51.0", "0.50.0")
    date, notes = agent.section(text, "0.50.0")
    assert date == "2026-02-15"
    assert notes.startswith("Group 0.50.0") and "First change of 0.50.0" in notes
    assert "0.51.0" not in notes and "Intro" not in notes
    assert agent.section(text, "0.49.0") is None


def test_releases_between_running_and_latest_newest_first():
    logs = {v: _changelog(v) for v in ("0.48.0", "0.49.0", "0.50.0", "0.51.0", "0.52.0")}
    got = agent.releases(logs, running="0.48.0", latest="0.51.0")
    assert [r["version"] for r in got] == ["0.51.0", "0.50.0", "0.49.0"]
    assert all(r["notes"] and r["date"] for r in got)


def test_releases_url_never_keeps_credentials_or_odd_hosts():
    assert agent.releases_url("https://github.com/o/r.git") == "https://github.com/o/r/releases"
    assert agent.releases_url("git@github.com:o/r.git") == "https://github.com/o/r/releases"
    own_key = "ssh://git@ssh.github.com:443/o/r.git"  # a server with its own key (D-CODE-KEY)
    assert agent.releases_url(own_key) == "https://github.com/o/r/releases"
    assert agent.releases_url("https://tok:x@github.com/o/r") == "https://github.com/o/r/releases"
    # The association's own address (D-UPDATES-ADDRESS): the agent and the page allow the same.
    own = agent.releases_url("https://updates.oakcreekhoa.com/HOA-Portal.git")
    assert own == "https://updates.oakcreekhoa.com/HOA-Portal/releases"
    for url in (own, "https://github.com/o/r/releases"):
        assert update_notes._REPO.match(url)
    for odd in (
        "https://updates.oakcreekhoa.com/other",
        "https://updates-oakcreekhoa.com/HOA-Portal",
    ):
        assert agent.releases_url(odd) == "" and not update_notes._REPO.match(odd + "/releases")
    assert agent.releases_url("https://evil.example/o/r") == ""
    assert agent.releases_url("file:///srv/repo") == ""


def test_the_cli_reads_tags_from_a_local_repository(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*a):
        subprocess.run(  # noqa: S603  # nosec B603
            [GIT, "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.test", *a],
            check=True,
            capture_output=True,
        )

    git("init", "-q", "-b", "main")
    git("remote", "add", "origin", "https://github.com/example-org/example-portal.git")
    for v in ("0.48.0", "0.49.0", "0.50.0"):
        (repo / "VERSION").write_text(v)
        (repo / "CHANGELOG.md").write_text(_changelog(v))
        git("add", ".")
        git("commit", "-q", "-m", f"Release {v}")
        git("tag", f"v{v}")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    out = subprocess.run(  # noqa: S603  # nosec B603
        [
            sys.executable,
            "infra/poc/release_notes.py",
            "--repo",
            str(repo),
            "--running",
            "0.48.0",
            "--latest",
            "0.50.0",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    data = json.loads(out)
    assert data["releases_url"] == "https://github.com/example-org/example-portal/releases"
    assert [r["version"] for r in data["releases"]] == ["0.50.0", "0.49.0"]
    assert "First change of 0.49.0" in data["releases"][1]["notes"]


def test_agent_script_records_notes_through_psql_variables_and_tolerates_old_databases():
    text = Path("infra/poc/portal-agent.sh").read_text()
    assert "release_notes.py" in text and 'record_release_notes "$version"' in text
    assert '-v notes="$out"' in text and ":'notes'::jsonb" in text
    block = text[text.index("record_release_notes() {") : text.index("check() {")]
    assert "|| true" in block and "2>/dev/null" in block


# --- the portal reads, checks and escapes what was recorded -------------------


@pytest.mark.django_db
def test_review_keeps_only_versions_between_installed_and_latest_newest_first():
    v1, v2, v3 = _next_versions()
    status = _status(
        [_rec("0.0.1"), _rec(v1), _rec(v3), _rec(v2), _rec("99.0.0"), _rec("bad"), "junk"],
        latest=v3,
    )
    rev = update_notes.review(status)
    assert rev.versions == [v3, v2, v1]
    assert rev.available and rev.installed == settings.APP_RELEASE


@pytest.mark.django_db
def test_notes_are_unavailable_when_the_newest_version_has_none():
    v1, v2, v3 = _next_versions()
    assert not update_notes.review(_status([_rec(v1), _rec(v2)], latest=v3)).available
    assert not update_notes.review(_status(None)).available
    assert not update_notes.review(_status("not a list")).available


def test_blocks_are_a_small_markdown_subset():
    got = update_notes.blocks(
        "Board and money\n- One item\n  that continues\n- Two\n\n## A heading\nplain\nlines\n"
    )
    assert [b.kind for b in got] == ["heading", "list", "heading", "para"]
    assert got[1].items == ["One item that continues", "Two"]
    assert got[3].text == "plain\nlines"


def test_action_needed_lines_are_picked_out():
    notes = "- Normal\n- Action needed: run the script\n  on the server\nAction needed: set a key\n"
    assert update_notes.action_items(notes) == ["run the script on the server", "set a key"]


# --- the pages ----------------------------------------------------------------


@pytest.mark.django_db
def test_review_page_lists_every_skipped_version_newest_first(client, admin):
    v1, v2, v3 = _next_versions()
    _status()
    page = client.get(reverse("system_update_review")).content.decode()
    assert settings.APP_RELEASE in page and "I've read the release notes" in page
    positions = [page.index(f'data-testid="release-{v}"') for v in (v3, v2, v1)]
    assert positions == sorted(positions)
    assert "2026-12-01" in page
    # Both buttons are disabled in the template until the box is ticked.
    for testid in ("install-now", "install-tonight"):
        tag = page[page.rindex("<button", 0, page.index(f'data-testid="{testid}"')) :]
        assert " disabled " in tag.split(">")[0] + " "
    assert "Install at 1:00 AM tonight" in page


@pytest.mark.django_db
def test_hostile_notes_are_escaped_never_rendered(client, admin):
    v1, v2, v3 = _next_versions()
    evil = (
        '<script>alert("x")</script>\n- <img src=x onerror=alert(1)>\n'
        "- [link](javascript:alert(1)) <b>bold</b> &amp;\n"
        "Action needed: <i>do</i> <script>bad()</script>"
    )
    _status([_rec(v3, evil), _rec(v2), _rec(v1)])
    page = client.get(reverse("system_update_review")).content.decode()
    assert "<script>alert" not in page and "<script>bad" not in page
    assert "<img src=x" not in page and "<b>bold</b>" not in page and "<i>do</i>" not in page
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in page
    assert "&lt;img src=x onerror=alert(1)&gt;" in page
    assert 'href="javascript:' not in page


@pytest.mark.django_db
def test_action_needed_lines_are_highlighted_above_the_notes(client, admin):
    v1, v2, v3 = _next_versions()
    _status([_rec(v3), _rec(v2, "- Fine\n- Action needed: add the new key"), _rec(v1)])
    page = client.get(reverse("system_update_review")).content.decode()
    box = page[page.index('data-testid="actions-box"') : page.index('id="notes"')]
    assert "Things to do before or after installing" in page
    assert f"{v2}:" in box and "add the new key" in box
    assert page.index('data-testid="actions-box"') < page.index('id="notes"')
    assert 'class="action-line"' in page
    # No such line, no box.
    _status()
    assert (
        'data-testid="actions-box"'
        not in client.get(reverse("system_update_review")).content.decode()
    )


@pytest.mark.django_db
def test_missing_notes_say_so_and_still_allow_installing(client, admin):
    _status(None)
    page = client.get(reverse("system_update_review")).content.decode()
    assert "Release notes aren't available yet" in page
    assert "they appear after the next update check" in page
    assert f'href="{URL}"' in page
    assert 'data-testid="install-now"' in page
    response = _review(
        client, action="install_update", confirm_notes="yes", latest_version=_next_versions()[2]
    )
    assert response.status_code == 302
    status = UpdateStatus.objects.get(pk=1)
    assert status.state == "requested"
    event = AuditEvent.objects.get(action="system.install_update")
    assert event.metadata["notes_available"] is False and event.metadata["versions"] == ""


@pytest.mark.django_db
def test_no_link_when_the_agent_recorded_no_valid_repository(client, admin):
    _status(None, releases_url="https://evil.example/x/releases")
    page = client.get(reverse("system_update_review")).content.decode()
    assert "evil.example" not in page and "Release notes aren't available yet" in page


@pytest.mark.django_db
@pytest.mark.parametrize("action", ["install_update", "schedule_update"])
def test_install_is_refused_without_the_tick(client, admin, action):
    _status()
    latest = _next_versions()[2]
    for post in ({}, {"confirm_notes": "no"}, {"confirm_notes": "on"}):
        response = _review(client, action=action, latest_version=latest, **post)
        assert response.status_code == 400
        assert "Check the box" in response.content.decode()
    assert UpdateStatus.objects.get(pk=1).state == "idle"
    assert not AuditEvent.objects.filter(action=f"system.{action}").exists()


@pytest.mark.django_db
@pytest.mark.parametrize("action", ["install_update", "schedule_update"])
def test_the_old_buttons_on_system_status_no_longer_install(client, admin, action):
    _status()
    response = client.post(reverse("system_status"), {"action": action, "confirm_notes": "yes"})
    assert response.status_code == 302 and response.url == reverse("system_update_review")
    assert UpdateStatus.objects.get(pk=1).state == "idle"


@pytest.mark.django_db
def test_install_after_the_tick_audits_the_versions_shown(client, admin):
    v1, v2, v3 = _next_versions()
    _status()
    response = _review(client, action="install_update", confirm_notes="yes", latest_version=v3)
    assert response.status_code == 302
    status = UpdateStatus.objects.get(pk=1)
    assert status.state == "requested" and status.requested_by == admin
    event = AuditEvent.objects.get(action="system.install_update")
    assert event.actor == admin
    assert event.metadata == {
        "versions": f"{v3},{v2},{v1}",
        "notes_available": True,
        "notes_confirmed": True,
    }


@pytest.mark.django_db
def test_a_scheduled_install_shows_the_same_review_and_audits_it(client, admin):
    v1, v2, v3 = _next_versions()
    _status()
    response = _review(client, action="schedule_update", confirm_notes="yes", latest_version=v3)
    assert response.status_code == 302
    status = UpdateStatus.objects.get(pk=1)
    assert status.state == "scheduled" and status.scheduled_for > timezone.now()
    event = AuditEvent.objects.get(action="system.schedule_update")
    assert event.metadata["versions"] == f"{v3},{v2},{v1}" and event.metadata["notes_confirmed"]
    assert "at" in event.metadata
    # Cancelling needs no review.
    client.post(reverse("system_status"), {"action": "cancel_schedule"})
    assert UpdateStatus.objects.get(pk=1).state == "idle"


@pytest.mark.django_db
def test_a_newer_version_found_while_reading_must_be_read_again(client, admin):
    _v1, v2, _v3 = _next_versions()
    _status()
    response = _review(client, action="install_update", confirm_notes="yes", latest_version=v2)
    assert response.status_code == 400 and "newer version" in response.content.decode()
    assert UpdateStatus.objects.get(pk=1).state == "idle"


@pytest.mark.django_db
def test_only_roles_that_may_install_today_reach_the_review(client, admin):
    _status()
    latest = _next_versions()[2]
    for user in (make_member(board=True), make_member(), make_member(roles=[Role.AUDITOR])):
        client.force_login(user)
        assert client.get(reverse("system_update_review")).status_code == 403
        response = _review(
            client, action="install_update", confirm_notes="yes", latest_version=latest
        )
        assert response.status_code == 403
    assert UpdateStatus.objects.get(pk=1).state == "idle"
    client.logout()
    assert client.get(reverse("system_update_review")).status_code == 302


@pytest.mark.django_db
def test_nothing_to_review_when_up_to_date(client, admin):
    UpdateStatus.get()
    page = client.get(reverse("system_update_review"))
    assert page.status_code == 200 and b"nothing to install" in page.content
    assert b"confirm_notes" not in page.content
    response = _review(client, action="install_update", confirm_notes="yes")
    assert response.status_code == 302 and response.url == reverse("system_status")
    assert UpdateStatus.objects.get(pk=1).state == "idle"


@pytest.mark.django_db
def test_system_status_links_to_the_review(client, admin):
    _status(changes="Fix one\nFix two")
    page = ops_page(client, "system_status").content.decode()
    assert "What's new" in page and "Fix one" in page
    assert page.count(reverse("system_update_review")) >= 3  # summary, Install now, tonight
    assert 'name="action" value="install_update"' not in page


def test_a_wrapped_action_needed_paragraph_is_one_highlighted_item():
    """0.61.0 (owner screenshot): the CHANGELOG wraps "Action needed:" over
    several lines; all of them are the one highlighted item, and the next
    paragraph is not swallowed."""
    from core import update_notes

    notes = (
        "Action needed: install this release before any later one. If System status says\n"
        "an update is still running after you install it, wait a minute: the next agent\n"
        "run clears it.\n"
        "\n"
        "Fixed\n"
        "- One thing.\n"
    )
    found = update_notes.blocks(notes)
    assert found[0].kind == "list" and found[0].action == [True]
    assert found[0].items[0].endswith("the next agent run clears it.")
    assert all(b.kind != "para" for b in found)
    items = update_notes.action_items(notes)
    assert items == [
        "install this release before any later one. If System status says an update is "
        "still running after you install it, wait a minute: the next agent run clears it."
    ]


@pytest.mark.django_db
def test_a_result_not_recorded_is_a_warning_not_a_failure(client, admin):
    """0.61.0 (owner screenshot): the agent's clean-up after an update that
    recorded no result shows as a warning with the version, not a red
    "Last update failed", and never ends with two full stops."""
    _status(
        behind=0,
        state="failed",
        message="The last update did not record its result, so whether it finished is not known. "
        "Now running v0.60.1 (6cf80183): if that is not the version you meant to install, "
        "install it again.",
    )
    page = client.get(reverse("sysadmin_area", args=["updates"])).content.decode()
    assert "Last update failed" not in page
    assert "did not record its result" in page and "expected.." not in page
    card = page.split('<div class="label">Version</div>')[0].rsplit('<div class="stat', 1)[1]
    assert "tone-warning" in card and "tone-danger" not in card


@pytest.mark.django_db
def test_a_real_failure_stays_red_with_one_full_stop(client, admin):
    _status(behind=0, state="failed", message="See the log on the VM.")
    page = ops_page(client, "system_status").content.decode()
    assert "Last update failed: See the log on the VM." in page and "VM.." not in page
