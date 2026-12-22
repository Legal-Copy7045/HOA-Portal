"""Microsoft Clarity on the site (owner 2026-12-05, Monday list item 15)."""

from __future__ import annotations

import html
from types import SimpleNamespace
from unittest import mock

import pytest
from django.conf import settings as dj_settings
from django.urls import get_resolver, reverse
from django.urls.resolvers import URLResolver

from audit.models import AuditEvent
from community import clarity
from community.models import CommunityProfile, Role
from community.tests.factories import LotFactory, make_member

pytestmark = pytest.mark.django_db

PROJECT = "abcd1234ef"


@pytest.fixture
def board():
    return make_member(board=True, lots=[LotFactory()])


@pytest.fixture
def owner():
    return make_member(lots=[LotFactory()])


@pytest.fixture
def sysadmin():
    return make_member(roles=[Role.SYSADMIN])


def _switch_on():
    CommunityProfile.objects.update_or_create(
        pk=CommunityProfile.get().pk,
        defaults={"clarity_enabled": True, "clarity_project_id": PROJECT},
    )


def _base_csp() -> str:
    """The site's own policy, as configured (no Clarity host)."""
    return " ".join(" ".join(v) for v in dj_settings.CONTENT_SECURITY_POLICY["DIRECTIVES"].values())


def _no_clarity(response):
    body = response.content.decode()
    assert "data-clarity" not in body
    assert "js/clarity.js" not in body
    assert "clarity.ms" not in response.get("Content-Security-Policy", "")


# --- Off by default -----------------------------------------------------------------------


def test_clarity_is_off_by_default():
    profile = CommunityProfile.get()
    assert profile.clarity_enabled is False
    assert profile.clarity_project_id == ""
    assert clarity.active_project_id() == ""


def test_csp_unchanged_and_no_script_when_off(client, owner):
    client.force_login(owner)
    response = client.get(reverse("help"))
    assert response.status_code == 200
    _no_clarity(response)
    csp = response["Content-Security-Policy"]
    assert "script-src 'self';" in csp or csp.endswith("script-src 'self'")
    assert "connect-src 'self'" in csp


def test_an_id_saved_but_switched_off_loads_nothing(client, owner):
    CommunityProfile.objects.filter(pk=CommunityProfile.get().pk).update(clarity_project_id=PROJECT)
    client.force_login(owner)
    _no_clarity(client.get(reverse("help")))


# --- On: loaded with strict masking, and the CSP widened on that page only -----------------


def test_on_an_allowed_page_the_script_loads_masked_and_csp_is_widened(client, owner):
    _switch_on()
    client.force_login(owner)
    response = client.get(reverse("help"))
    body = response.content.decode()
    assert 'data-clarity-mask="True"' in body
    assert f'data-clarity-id="{PROJECT}"' in body
    assert "js/clarity.js" in body
    csp = response["Content-Security-Policy"]
    assert "https://www.clarity.ms" in csp
    assert "https://scripts.clarity.ms" in csp
    # The rest of the policy stays the site's own.
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "object-src 'none'" in csp
    assert "'unsafe-inline'" not in csp


def test_the_widened_policy_names_only_clarity_hosts():
    hosts = {h for hosts in clarity.CSP_UPDATE.values() for h in hosts}
    for host in hosts:
        assert host.startswith("https://")
        assert host.endswith((".clarity.ms", "c.bing.com"))


def test_an_htmx_partial_never_loads_it(client, owner):
    _switch_on()
    client.force_login(owner)
    response = client.get(reverse("help"), HTTP_HX_REQUEST="true")
    assert "clarity.ms" not in response.get("Content-Security-Policy", "")


# --- Never on an excluded page --------------------------------------------------------------

EXCLUDED_PAGES = [
    "my_account",
    "documents",
    "voting",
    "keys_connections",
    "system_status",
    "server_tasks",
    "sysadmin_activity",
    "inbox",
    "mfa_index",
]


@pytest.mark.parametrize("name", EXCLUDED_PAGES)
def test_never_loaded_on_an_excluded_page(client, name):
    _switch_on()
    user = make_member(board=True, lots=[LotFactory()], roles=[Role.SYSADMIN])
    client.force_login(user)
    response = client.get(reverse(name))
    _no_clarity(response)


@pytest.mark.parametrize("name", ["account_login", "home", "signin_help", "recovery_request"])
def test_never_loaded_for_a_signed_out_visitor(client, name):
    _switch_on()
    _no_clarity(client.get(reverse(name)))


def _all_patterns(resolver=None):
    resolver = resolver or get_resolver()
    for p in resolver.url_patterns:
        if isinstance(p, URLResolver):
            yield from _all_patterns(p)
        elif p.name:
            yield p


SENSITIVE_MODULES = (
    "allauth.",
    "accounts.",
    "payments.",
    "documents.",
    "comms.inbox_views",
    "core.keys_views",
    "core.server_task_views",
    "governance.voting_views",
    "governance.election_views",
    "governance.live_views",
    "audit.",
)
SENSITIVE_WORDS = ("vote", "ballot", "payment", "stripe", "autopay", "upload", "document", "inbox")


@pytest.mark.parametrize("pattern", list(_all_patterns()), ids=lambda p: p.name)
def test_every_sensitive_address_is_excluded(pattern):
    """Sign-in steps, payments and Stripe, ballots and votes, documents and
    uploads, the inbox, Keys and connections and the server pages: whatever
    page is added later in those areas is excluded too."""
    module = getattr(pattern.callback, "__module__", "")
    view_class = getattr(pattern.callback, "view_class", None)
    if view_class is not None:
        module = view_class.__module__
    sensitive = module.startswith(SENSITIVE_MODULES) or any(
        w in pattern.name for w in SENSITIVE_WORDS
    )
    if not sensitive:
        return
    request = SimpleNamespace(
        resolver_match=SimpleNamespace(url_name=pattern.name, func=pattern.callback)
    )
    assert clarity.page_excluded(request), pattern.name


def test_an_unresolved_page_is_excluded():
    assert clarity.page_excluded(SimpleNamespace(resolver_match=None))


def test_a_fault_leaves_clarity_off(rf, owner):
    _switch_on()
    request = rf.get("/help/")
    request.user = owner
    with mock.patch.object(clarity, "page_excluded", side_effect=RuntimeError):
        assert clarity.project_for(request) == ""


# --- Who changes it, and what is recorded -----------------------------------------------------


def test_board_member_switches_it_on_alone_audited_and_board_told(
    client, board, django_capture_on_commit_callbacks
):
    client.force_login(board)
    with (
        mock.patch("community.tasks.notify_board.defer") as told,
        django_capture_on_commit_callbacks(execute=True),
    ):
        response = client.post(
            reverse("clarity_settings"), {"project_id": " ABCD1234EF ", "enabled": "on"}
        )
    assert response.status_code == 302
    profile = CommunityProfile.get()
    assert profile.clarity_enabled is True
    assert profile.clarity_project_id == PROJECT
    told.assert_called_once_with(kind="clarity_changed")
    events = AuditEvent.objects.filter(action="community.clarity_changed")
    assert {e.metadata["setting"] for e in events} == {"clarity_enabled", "clarity_project_id"}
    for event in events:
        assert PROJECT not in str(event.metadata)


def test_the_sysadmin_may_change_it(client, sysadmin):
    client.force_login(sysadmin)
    with mock.patch("community.tasks.notify_board.defer"):
        client.post(reverse("clarity_settings"), {"project_id": PROJECT, "enabled": "on"})
    assert CommunityProfile.get().clarity_enabled is True


@pytest.mark.parametrize("who", ["owner", "manager", "auditor", "arc"])
def test_others_are_refused(client, who):
    roles = {"manager": [Role.MANAGER], "auditor": [Role.AUDITOR], "arc": [Role.ARC_REVIEWER]}
    user = make_member(lots=[LotFactory()], roles=roles.get(who, []))
    client.force_login(user)
    assert client.get(reverse("clarity_settings")).status_code == 403
    response = client.post(reverse("clarity_settings"), {"project_id": PROJECT, "enabled": "on"})
    assert response.status_code == 403
    assert CommunityProfile.get().clarity_enabled is False
    assert not AuditEvent.objects.filter(action="community.clarity_changed").exists()


@pytest.mark.parametrize("bad", ["abc", "abcd-1234", "<script>", "abcdefghijklmnop", "ab cd1234"])
def test_a_malformed_project_id_is_refused(client, board, bad):
    client.force_login(board)
    response = client.post(
        reverse("clarity_settings"), {"project_id": bad, "enabled": "on"}, follow=True
    )
    assert "Enter the Clarity project ID" in html.unescape(response.content.decode())
    assert CommunityProfile.get().clarity_enabled is False


def test_switching_on_without_an_id_is_refused(board):
    with pytest.raises(clarity.ClarityError):
        clarity.save(enabled=True, project_id="", actor=board)


def test_switching_off_is_audited_with_its_state(board):
    with mock.patch("community.tasks.notify_board.defer"):
        clarity.save(enabled=True, project_id=PROJECT, actor=board)
        assert clarity.save(enabled=False, project_id=PROJECT, actor=board) == ["clarity_enabled"]
    last = AuditEvent.objects.filter(action="community.clarity_changed").latest("pk")
    assert last.metadata == {"setting": "clarity_enabled", "enabled": False}


def test_saving_nothing_new_records_nothing(board):
    assert clarity.save(enabled=False, project_id="", actor=board) == []
    assert not AuditEvent.objects.filter(action="community.clarity_changed").exists()


# --- Help page line and the setup wizard ----------------------------------------------------------


def test_help_page_says_so_only_while_on(client, owner):
    client.force_login(owner)
    page = client.get(reverse("help")).content.decode()
    assert 'data-testid="help-privacy"' in page
    assert "Microsoft Clarity" not in page
    _switch_on()
    page = client.get(reverse("help")).content.decode()
    assert 'data-testid="help-clarity"' in page


def test_the_setup_wizard_has_the_step(client, board):
    client.force_login(board)
    page = html.unescape(client.get(reverse("setup_step", args=["site_use"])).content.decode())
    assert "Microsoft Clarity" in page
    assert reverse("clarity_settings") in page
    assert reverse("site_use") in page


# --- 0.77.0 security review R-2: no page address that names people ------------------------


def test_clarity_never_loads_on_an_address_with_a_query_string():
    from types import SimpleNamespace

    from community import clarity

    match = SimpleNamespace(url_name="help", func=SimpleNamespace(__module__="core.views"))
    plain = SimpleNamespace(resolver_match=match, META={"QUERY_STRING": ""})
    searched = SimpleNamespace(resolver_match=match, META={"QUERY_STRING": "q=Pat"})
    assert clarity.page_excluded(plain) is False
    assert clarity.page_excluded(searched) is True


@pytest.mark.parametrize("name", ["search", "people", "person_detail", "directory", "fresh_resume"])
def test_clarity_never_loads_on_pages_that_name_people(name):
    from types import SimpleNamespace

    from community import clarity

    match = SimpleNamespace(url_name=name, func=SimpleNamespace(__module__="core.views"))
    assert clarity.page_excluded(SimpleNamespace(resolver_match=match, META={})) is True


def test_the_loader_asks_microsoft_to_store_nothing_for_advertising():
    """D-PRIVACY-POLICY: the public policy says so."""
    from pathlib import Path

    from django.conf import settings

    script = (Path(settings.BASE_DIR) / "static/js/clarity.js").read_text()
    ask = 'window.clarity("consentv2", { ad_Storage: "denied", analytics_Storage: "granted" });'
    assert script.index(ask) < script.index("document.head.appendChild(tag)")
