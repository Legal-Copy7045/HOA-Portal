"""0.68.0 walkthrough fixes for long pages (phone layout, b068).

WD-BOARD-027: System status and Server tasks lead with what to do first; the
other sections and the task descriptions fold, and the tasks are grouped.
Presentation only: who may see or start anything is unchanged."""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from community.models import Account, AccountContact, ContactKind, Role
from community.tests.factories import LotFactory, make_member
from community.tests.test_notice_consent import _contact
from core.health import Result
from core.models import UpdateStatus
from core.scoping import system_access
from core.tests.ops_pages import ops_page

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin():
    return make_member(roles=[Role.SYSADMIN])


def _checks(monkeypatch, results):
    from core import views

    monkeypatch.setattr(views, "run_checks", lambda: list(results))


# --- System status --------------------------------------------------------------------------


def test_status_leads_with_the_failing_checks(client, admin, monkeypatch):
    _checks(
        monkeypatch,
        [
            Result("database", "Database", True, "Responding"),
            Result("jobs", "Background jobs", False, "12 jobs waiting"),
            Result("provider_storage", "File store (provider test)", False, "Probe failed"),
            Result("memory", "Server memory", False, "Low"),
        ],
    )
    client.force_login(admin)
    # D-SYSADMIN: the failing checks lead the dashboard's Needs action and
    # the Health checks page; each opens the area that holds it.
    dashboard = client.get(reverse("sysadmin_home"))
    first = dashboard.context["failing"]
    assert [d["label"] for d in first] == [
        "Background jobs",
        "File store (provider test)",
        "Server memory",
    ]
    assert [d["anchor"] for d in first] == ["jobs", "providers", "health"]
    jobs = reverse("sysadmin_area", args=["errors"]) + "#jobs"
    assert f'href="{jobs}"' in dashboard.content.decode()
    html = client.get(reverse("sysadmin_area", args=["health"])).content.decode()
    assert html.index('data-testid="do-first"') < html.index('id="health"')
    assert f'href="{jobs}"' in html and "12 jobs waiting" in html
    # The sections below fold; the ones holding a problem start open.
    assert (
        '<details class="card collapsible status-fold" id="health" open data-collapse-narrow>'
        in html
    )
    assert '<details class="card collapsible status-fold" id="providers" open>' in html
    errors = client.get(reverse("sysadmin_area", args=["errors"])).content.decode()
    assert '<details class="card collapsible status-fold" id="timeline">' in errors


def test_status_says_all_is_well_when_nothing_fails(client, admin, monkeypatch):
    _checks(monkeypatch, [Result("database", "Database", True, "Responding")])
    client.force_login(admin)
    html = client.get(reverse("sysadmin_area", args=["health"])).content.decode()
    assert "Every health check passes." in html and "Do these first" not in html
    errors = client.get(reverse("sysadmin_area", args=["errors"])).content.decode()
    assert '<details class="card collapsible status-fold" id="jobs">' in errors


@pytest.mark.parametrize("who", ["owner", "manager", "auditor"])
def test_status_is_still_refused_to_others(client, who):
    user = {
        "owner": lambda: make_member(lots=[LotFactory()]),
        "manager": lambda: make_member(roles=[Role.MANAGER]),
        "auditor": lambda: make_member(roles=[Role.AUDITOR]),
    }[who]()
    client.force_login(user)
    assert ops_page(client, "system_status").status_code == 403


# --- Server tasks ---------------------------------------------------------------------------


def _agent_alive():
    UpdateStatus.objects.update_or_create(pk=1, defaults={"agent_seen_at": timezone.now()})


def test_tasks_are_grouped_with_folded_descriptions(client, admin):
    from core import host_tasks
    from core.server_task_views import TASK_GROUPS

    _agent_alive()
    client.force_login(admin)
    response = ops_page(client, "server_tasks")
    html = response.content.decode()
    groups = response.context["task_groups"]
    titles = [g["title"] for g in groups]
    assert titles[0] == "Backups and recovery" and "Keys, passwords and the tunnel" in titles
    # Every offered task is in exactly one group; none is lost or doubled.
    grouped = [str(t.kind) for g in groups for t in g["tasks"]]
    assert sorted(grouped) == sorted(str(t.kind) for t in host_tasks.offered())
    assert "Other" not in titles  # every kind today has a named group
    named = {k for _title, kinds in TASK_GROUPS for k in kinds}
    assert {str(t.kind) for t in host_tasks.offered()} <= named
    # D-SYSADMIN: each area page lists its own tasks, folded the same way.
    assert '<details class="task-about"><summary>What it does</summary>' in html
    health = client.get(reverse("sysadmin_area", args=["health"])).content.decode()
    assert health.count('value="test_email"') == 1  # the test email sits once, in Health


def test_tasks_do_first_lists_missing_backups(client, admin):
    _agent_alive()
    client.force_login(admin)
    response = ops_page(client, "server_tasks")
    labels = [d["label"] for d in response.context["do_first"]]
    assert "Backups need attention" in labels
    backups = client.get(reverse("sysadmin_area", args=["backups"])).content.decode()
    assert backups.index('data-testid="tasks-do-first"') < backups.index('id="backups"')


def test_tasks_do_first_gives_the_board_no_task_links(client):
    board = make_member(board=True)
    client.force_login(board)
    html = ops_page(client, "server_tasks").content.decode()
    assert 'name="kind"' not in html and 'value="test_email"' not in html
    html = client.get(reverse("sysadmin_area", args=["backups"])).content.decode()
    assert 'data-testid="tasks-do-first"' in html
    block = html.split('data-testid="tasks-do-first"', 1)[1].split("</section>", 1)[0]
    # A board member sees what needs doing, but no link to start a task.
    assert f'href="{reverse("dr_test")}"' not in block
    assert 'href="#backups"' in block


# --- WP-HOME-025: My profile in parts (five since 0.88.0); the notices explanation folds -------


def test_profile_folds_the_notices_explanation_and_has_three_parts(client):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    html = client.get(reverse("my_profile")).content.decode()
    assert "<summary>What does this cover?</summary>" in html
    about = html.split('data-testid="notice-about"', 1)[1].split("</details>", 1)[0]
    assert "They include:" in about  # the full explanation is still there, folded
    # 0.88.0 (owner 2026-12-08, the owner's mockup): six cards two by two
    # (About me, How we reach you, Owner directory, Email updates, Sign-in and
    # security, Words and data), then Appearance across; no jump links.
    anchors = [
        "about",
        "reach",
        "directory",
        "contact",
        "choices",
        "security",
        "words",
        "appearance",
    ]
    positions = [html.index(f'id="{a}"') for a in anchors]
    assert positions == sorted(positions)
    grid = html.split('class="profile-grid', 1)[1].split('id="appearance"', 1)[0]
    assert all(f'id="{a}"' in grid for a in anchors[:-1])
    assert "<h2>Neighbor directory</h2>" in html and "<h2>Email updates</h2>" in html
    assert 'id="app-data"' not in html and 'data-testid="profile-parts"' not in html


def test_contact_details_run_across_the_page_when_open(client):
    """Edit contact details opens in its own card across the page, its sections
    two by two, so no empty column is left beside it (owner 2026-12-22)."""
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    html = client.get(reverse("my_profile")).content.decode()
    reach = html.split('id="reach"', 1)[1].split("</section>", 1)[0]
    assert 'id="notices"' in reach and 'id="contact-details"' not in reach
    card = html.split('id="contact"', 1)[1].split("</section>", 1)[0]
    # After the first grid of cards, so it is as wide as the page.
    before = html.split('<section class="card reach" id="contact"', 1)[0]
    assert before.rsplit("</section>", 1)[1].strip() == "</div>"
    assert "<h2>Contact details</h2>" in card
    form_grid = card.split('class="grid grid-2 grid-fill"', 1)[1]
    assert all(f'id="{a}"' in form_grid for a in ("email", "phone", "mailing"))
    assert owner.email in card.split('id="contact-details"', 1)[0]


@pytest.mark.parametrize("directory", [True, False])
def test_contact_details_for_a_tenant_leave_no_empty_column(client, directory):
    """A tenant has no notices choice; without a directory card either, About me takes the row."""
    tenant = _contact(ContactKind.TENANT)
    if not directory:  # a sale is recorded ahead: no neighbor directory choice
        with system_access("t"):
            pk = AccountContact.objects.get(person__user=tenant).account_id
            closing = timezone.localdate() + timedelta(days=9)
            Account.objects.filter(pk=pk).update(closed_on=closing)
    client.force_login(tenant)
    html = client.get(reverse("my_profile")).content.decode()
    assert 'id="reach"' not in html and html.count('id="contact"') == 1
    assert ('id="directory"' in html) is directory
    grid = html.split('class="profile-grid"', 1)[1].split('id="contact"', 1)[0]
    assert grid.count("</section>") == (2 if directory else 1)  # an odd last card takes the row
    assert "grid-tall" not in html


# --- WP-HOME-026: the resale request is filled in; "Selling your home?" on My account -----------


def test_resale_form_is_filled_in_for_an_owner_with_one_home(client):
    lot = LotFactory()
    owner = make_member(lots=[lot])
    client.force_login(owner)
    response = client.get(reverse("resales"))
    form = response.context["form"]
    assert form.initial["lot"] == lot.pk
    assert form.fields["lot"].empty_label is None
    assert form.initial["requester_name"] == owner.person.display_name
    assert form.initial["requester_email"] == owner.email
    assert "---------" not in response.content.decode()


def test_resale_form_keeps_the_choice_for_two_homes(client):
    owner = make_member(lots=[LotFactory(), LotFactory()])
    client.force_login(owner)
    form = client.get(reverse("resales")).context["form"]
    assert "lot" not in form.initial and form.fields["lot"].empty_label is not None
    assert form.initial["requester_name"] == owner.person.display_name


def test_resale_form_for_the_board_fills_in_nothing(client):
    board = make_member(board=True)
    client.force_login(board)
    form = client.get(reverse("resales")).context["form"]
    assert "requester_name" not in form.initial and "requester_email" not in form.initial


def test_selling_card_sits_under_how_to_pay_for_owners_only(client):
    lot = LotFactory()
    owner = make_member(lots=[lot])
    client.force_login(owner)
    html = client.get(reverse("my_account")).content.decode()
    assert html.count('data-testid="selling-card"') == 1
    assert html.index('data-testid="how-to-pay"') < html.index('data-testid="selling-card"')
    assert html.index('data-testid="selling-card"') < html.index("<h3>Statement</h3>")


# --- WD-BOARD-018: Who can do what and Board permissions open on your own role ------------------


def test_who_can_do_what_opens_on_your_own_role(client):
    board = make_member(board=True, lots=[LotFactory()])
    client.force_login(board)
    response = client.get(reverse("who_can_do_what"))
    assert response.context["map"]["role"] == "board"  # the widest role, not Owner
    html = response.content.decode()
    assert 'data-testid="rm-showing"' in html and "?role=all" in html
    assert '<details class="card rm-area collapsible" data-testid="rm-area">' in html
    every = client.get(reverse("who_can_do_what"), {"role": "all"})
    assert every.context["map"]["role"] == ""
    assert len(every.context["map"]["columns"]) > 1


def test_who_can_do_what_opens_areas_when_searching(client):
    board = make_member(board=True)
    client.force_login(board)
    html = client.get(reverse("who_can_do_what"), {"q": "invoice"}).content.decode()
    assert '<details class="card rm-area collapsible" data-testid="rm-area" open>' in html


def test_simplified_page_opens_on_the_owner_role(client):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    response = client.get(reverse("who_can_do_what"))
    assert response.status_code == 200 and response.context["simple"]
    assert response.context["map"]["role"] == "owner"


def test_board_permissions_open_on_your_own_office(client):
    from community.models import Office, OfficeHolding
    from community.tests.factories import days_ago
    from core import policy
    from core.scoping import system_access

    treasurer = make_member(board=True)
    with system_access("test: an office"):
        OfficeHolding.objects.create(
            person=treasurer.person, office=Office.TREASURER, start_date=days_ago(30)
        )
    policy.invalidate_roles()
    client.force_login(treasurer)
    response = client.get(reverse("board_permissions"))
    assert response.context["office"] == Office.TREASURER
    view = response.context["office_view"]
    assert view["may"] == view["total"] > 0 and not view["not_allowed"]
    html = response.content.decode()
    assert "What the treasurer may take" in html
    areas = html.count('data-testid="matrix-area" data-collapse-narrow>')
    assert areas and 'data-testid="matrix-area" data-collapse-narrow open>' not in html
    # The whole matrix, on request, with every area open (and still editable).
    html = client.get(reverse("board_permissions"), {"office": "all"}).content.decode()
    assert html.count('data-testid="matrix-area" data-collapse-narrow open>') == areas
    assert 'name="a__' in html


def test_board_permissions_stay_refused_to_others(client):
    for user in (make_member(lots=[LotFactory()]), make_member(roles=[Role.MANAGER])):
        client.force_login(user)
        assert client.get(reverse("board_permissions"), {"office": "all"}).status_code in (
            403,
            404,
        )


def test_status_sends_online_payments_to_the_stripe_differences(client, monkeypatch):
    """Owner 2026-12-04: "Online payments" under Do these first opened only
    the Health checks fold; it now opens Finance -> Online payments at the
    differences, where each one is explained and closed."""
    _checks(
        monkeypatch,
        [Result("payments", "Online payments", False, "4 difference(s) with Stripe (22 h ago)")],
    )
    from core import features
    from core.policy import SYSTEM

    features.set_feature("online_payments", True, actor=SYSTEM)
    board = make_member(board=True, roles=[Role.SYSADMIN])
    client.force_login(board)
    html = ops_page(client, "system_status").content.decode()
    target = reverse("online_payments") + "#stripe-differences"
    assert f'href="{target}"' in html
    assert client.get(reverse("online_payments")).status_code == 200


def test_status_keeps_online_payments_on_the_page_without_finance(client, admin, monkeypatch):
    """A sysadmin who may not open Finance is not sent to a page that refuses them."""
    from core import policy

    _checks(monkeypatch, [Result("payments", "Online payments", False, "1 difference(s)")])
    client.force_login(admin)
    response = ops_page(client, "system_status")
    if policy.can(admin, "finance.view"):
        pytest.skip("this role map lets a sysadmin open Finance")
    # D-SYSADMIN: it opens its row on Health checks.
    assert response.context["do_first"][0]["href"] == (
        reverse("sysadmin_area", args=["health"]) + "#health"
    )
    assert reverse("online_payments") not in response.content.decode()


def test_the_link_under_the_sign_in_card_is_white_on_the_picture(client):
    """Owner 2026-12-22: the Privacy policy link was dark on the background picture."""
    page = client.get(reverse("account_login")).content.decode()
    assert re.search(r'<p class="auth-foot">[^<]*<a href="[^"]*" data-testid="privacy-link">', page)
    css = (Path(settings.BASE_DIR) / "static/css/site.css").read_text()
    for state in ("", ":visited", ":hover"):
        assert re.search(
            rf"\.auth\.has-bg \.auth-foot a{state}(?:,[^{{]*)? \{{ color: inherit; \}}", css
        )
