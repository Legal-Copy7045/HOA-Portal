"""Colour schemes (D182): a person's own mode and scheme, the community
default, the environment bar and its copy/restore safety."""

from __future__ import annotations

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from community.models import CommunityProfile, Role
from community.tests.factories import LotFactory, make_member
from core import appearance, env_appearance, palettes

pytestmark = pytest.mark.django_db

ROLES = {
    "owner": {},
    "board": {"board": True},
    "manager": {"roles": [Role.MANAGER]},
    "arc": {"roles": [Role.ARC_REVIEWER]},
    "auditor": {"roles": [Role.AUDITOR]},
    "sysadmin": {"roles": [Role.SYSADMIN]},
}


def _member(kind):
    kwargs = dict(ROLES[kind])
    if kind in ("owner", "board"):
        kwargs["lots"] = [LotFactory()]
    return make_member(**kwargs)


def _html_tag(response) -> str:
    text = response.content.decode()
    return text[text.index("<html") : text.index(">", text.index("<html")) + 1]


@pytest.fixture
def dev(monkeypatch):
    monkeypatch.setattr("comms.testmail.active", lambda: True)


@pytest.fixture
def testbox(settings):
    settings.ENVIRONMENT = "test"


# --- Personal choice ------------------------------------------------------------------


@pytest.mark.parametrize("kind", list(ROLES))
def test_each_role_sets_and_sees_its_own_choice_and_never_anothers(client, kind):
    me, other = _member(kind), _member("owner")
    client.force_login(me)
    page = client.get(reverse("my_profile"))
    assert page.status_code == 200
    assert 'data-testid="appearance-card"' in page.content.decode()
    r = client.post(
        reverse("appearance_save"), {"theme_mode": "dark", "color_scheme": "plum"}, follow=True
    )
    assert r.status_code == 200
    me.refresh_from_db(), other.refresh_from_db()
    assert (me.theme_mode, me.color_scheme) == ("dark", "plum")
    assert (other.theme_mode, other.color_scheme) == ("system", "")
    # The server draws it: no flash.
    tag = _html_tag(client.get(reverse("home"), follow=True))
    assert 'data-theme="dark"' in tag and 'data-scheme="plum"' in tag
    # Another login sees its own.
    client.force_login(other)
    tag = _html_tag(client.get(reverse("my_profile")))
    assert "data-theme" not in tag and 'data-scheme="community"' in tag
    page = client.get(reverse("my_profile")).content.decode()
    assert 'value="system" data-preview-mode="system" checked' in page


def test_a_bad_choice_is_refused_and_changes_nothing(client):
    me = _member("owner")
    client.force_login(me)
    client.post(reverse("appearance_save"), {"theme_mode": "neon", "color_scheme": "plum"})
    client.post(reverse("appearance_save"), {"theme_mode": "light", "color_scheme": "nope"})
    me.refresh_from_db()
    assert (me.theme_mode, me.color_scheme) == ("system", "")


def test_the_appearance_form_needs_a_post_and_a_login(client):
    assert client.get(reverse("appearance_save")).status_code in (302, 405)
    r = client.post(reverse("appearance_save"), {"theme_mode": "dark"})
    assert r.status_code == 302 and "login" in r["Location"]


def test_system_mode_writes_no_theme_and_light_and_dark_do(client):
    me = _member("owner")
    client.force_login(me)
    assert "data-theme" not in _html_tag(client.get(reverse("my_profile")))
    appearance.set_personal(me, mode="light", scheme="blue")
    assert 'data-theme="light"' in _html_tag(client.get(reverse("my_profile")))


# --- Community default ----------------------------------------------------------------


def test_the_community_default_applies_to_unset_logins_and_sign_in_pages(client):
    board = _member("board")
    client.force_login(board)
    r = client.post(reverse("color_settings"), {"color_scheme": "teal"})
    assert r.status_code == 302
    assert CommunityProfile.get().default_color_scheme == "teal"
    # An unset login follows the default; one with its own choice keeps it.
    owner = _member("owner")
    client.force_login(owner)
    assert 'data-scheme="teal"' in _html_tag(client.get(reverse("my_profile")))
    appearance.set_personal(owner, mode="system", scheme="blue")
    assert 'data-scheme="blue"' in _html_tag(client.get(reverse("my_profile")))
    # The sign-in page: the community default, whatever anyone chose.
    client.logout()
    tag = _html_tag(client.get(reverse("account_login")))
    assert 'data-scheme="teal"' in tag and "data-theme" not in tag


def test_the_default_is_audited_by_setting_name_with_no_personal_data(client):
    board = _member("board")
    client.force_login(board)
    client.post(reverse("color_settings"), {"color_scheme": "slate"})
    event = AuditEvent.objects.filter(action="community.color_scheme_default_changed").get()
    assert event.metadata == {"setting": "default_color_scheme", "scheme": "slate"}
    assert board.email not in str(event.metadata)
    client.post(reverse("color_settings"), {"color_scheme": "slate"})  # unchanged: no new row
    assert AuditEvent.objects.filter(action="community.color_scheme_default_changed").count() == 1


@pytest.mark.parametrize("kind", ["owner", "manager", "arc", "auditor", "sysadmin"])
def test_only_a_board_member_sets_the_default(client, kind):
    client.force_login(_member(kind))
    assert client.get(reverse("color_settings")).status_code in (403, 404)
    client.post(reverse("color_settings"), {"color_scheme": "plum"})
    assert CommunityProfile.get().default_color_scheme == ""
    with pytest.raises(PermissionDenied):
        appearance.set_community_default(scheme="plum", actor=_member(kind))


def test_an_unknown_default_is_refused(client):
    client.force_login(_member("board"))
    client.post(reverse("color_settings"), {"color_scheme": "nope"})
    assert CommunityProfile.get().default_color_scheme == ""


# --- The environment bar --------------------------------------------------------------


def test_production_has_no_bar_by_default(client):
    client.force_login(_member("owner"))
    page = client.get(reverse("my_profile")).content.decode()
    assert "site-bar" not in page and 'data-testid="test-env-banner"' not in page


def test_the_development_site_shows_an_amber_bar(client, dev):
    client.force_login(_member("owner"))
    page = client.get(reverse("my_profile")).content.decode()
    assert 'data-testid="env-bar"' in page and "bar-amber" in page
    assert "Development site" in page


def test_the_test_box_keeps_its_red_banner_and_text(client, testbox):
    page = client.get(reverse("account_login")).content.decode()
    assert 'data-testid="test-env-banner"' in page and "bar-red" in page
    assert "TEST — not the live portal" in page
    assert "Masked copy of production" in page


@pytest.mark.parametrize("env", ["dev", "test"])
@pytest.mark.parametrize(
    "scheme,mode", [("contrast", "dark"), ("plum", "light"), ("blue", "system")]
)
def test_a_personal_choice_never_hides_the_environment_bar(
    client, settings, monkeypatch, env, scheme, mode
):
    if env == "dev":
        monkeypatch.setattr("comms.testmail.active", lambda: True)
    else:
        settings.ENVIRONMENT = "test"
    me = _member("owner")
    appearance.set_personal(me, mode=mode, scheme=scheme)
    client.force_login(me)
    page = client.get(reverse("my_profile")).content.decode()
    assert "site-bar" in page
    assert f'data-scheme="{scheme}"' in page


def test_the_tab_colour_and_icon_follow_the_bar(client, dev):
    me = _member("owner")
    client.force_login(me)
    page = client.get(reverse("my_profile")).content.decode()
    amber = palettes.BAR_COLORS["amber"][1]
    assert f'content="{amber}" media="(prefers-color-scheme: light)"' in page
    assert reverse("environment_favicon") in page
    icon = client.get(reverse("environment_favicon"))
    assert icon.status_code == 200 and icon["Content-Type"] == "image/svg+xml"
    assert amber in icon.content.decode()


def test_no_environment_icon_where_there_is_no_bar(client):
    assert client.get(reverse("environment_favicon")).status_code == 404


def test_a_sysadmin_changes_this_sites_colour_and_label_audited(client, dev):
    admin = _member("sysadmin")
    client.force_login(admin)
    assert client.get(reverse("environment_colors")).status_code == 200
    r = client.post(reverse("environment_colors"), {"color": "purple", "label": "Staging"})
    assert r.status_code == 302
    bar = env_appearance.bar()
    assert bar.color == "purple" and bar.text == "Staging"
    events = AuditEvent.objects.filter(action="core.environment_appearance_changed")
    assert {e.metadata["setting"] for e in events} == {"environment_color", "environment_label"}
    assert "Staging" not in str([e.metadata for e in events])  # a label's text is not logged
    page = client.get(reverse("home"), follow=True).content.decode()
    assert "bar-purple" in page and "Staging" in page


def test_production_can_turn_a_bar_on_and_off(client):
    client.force_login(_member("sysadmin"))
    client.post(reverse("environment_colors"), {"color": "blue", "label": "Prod"})
    assert env_appearance.bar().color == "blue"
    client.post(reverse("environment_colors"), {"color": "none", "label": ""})
    assert env_appearance.bar() is None


def test_the_test_box_cannot_lose_its_bar(client, testbox):
    client.force_login(_member("sysadmin"))
    client.post(reverse("environment_colors"), {"color": "none", "label": ""})
    assert env_appearance.bar().color == "red"
    client.post(reverse("environment_colors"), {"color": "blue", "label": "QA"})
    bar = env_appearance.bar()
    assert bar.color == "blue" and bar.text == "TEST — not the live portal" and bar.label == "QA"


def test_a_bad_label_is_refused(client, dev):
    client.force_login(_member("sysadmin"))
    client.post(reverse("environment_colors"), {"color": "amber", "label": "<script>"})
    assert env_appearance.bar().text == "Development site"


@pytest.mark.parametrize("kind", ["owner", "board", "manager", "arc", "auditor"])
def test_only_a_sysadmin_changes_environment_colours(client, kind):
    client.force_login(_member(kind))
    assert client.get(reverse("environment_colors")).status_code in (403, 404)
    client.post(reverse("environment_colors"), {"color": "blue", "label": "x"})
    assert env_appearance.bar() is None


# --- Copies and restores keep the target's colour -------------------------------------


def test_a_copied_or_restored_database_keeps_the_target_environments_colour(client, settings):
    """Production's row (its fingerprint) rides along in a database copy or a
    backup restore; the test box never reads it and keeps its own default."""
    from core.models import EnvironmentAppearance

    # On production: the sysadmin picks purple for the live site.
    settings.SECRET_KEY = "production-server-secret"  # nosec B105 (a fictional test value)
    client.force_login(_member("sysadmin"))
    client.post(reverse("environment_colors"), {"color": "purple", "label": "Prod"})
    assert env_appearance.bar().color == "purple"
    production_rows = list(EnvironmentAppearance.objects.values())
    assert production_rows
    # The database is copied or restored onto the test box: same rows, another
    # server (its own secret) and environment.
    settings.ENVIRONMENT = "test"
    settings.SECRET_KEY = "test-box-server-secret"  # nosec B105 (a fictional test value)
    from core import request_cache

    request_cache.forget("env.bar")
    assert list(EnvironmentAppearance.objects.values()) == production_rows
    bar = env_appearance.bar()
    assert bar.color == "red" and bar.text == "TEST — not the live portal"
    assert "Prod" not in (bar.label, bar.text)
    # Settings page on the test box shows its own default, not the copied row.
    assert env_appearance.settings_view()["color"] == "red"


def test_the_test_boxs_own_row_is_not_changed_by_a_copy_of_production_rows(settings):
    from core.models import EnvironmentAppearance

    settings.ENVIRONMENT = "test"
    settings.SECRET_KEY = "test-box-server-secret"  # nosec B105 (a fictional test value)
    admin = _member("sysadmin")
    env_appearance.save(color="teal", label="QA", actor=admin)
    EnvironmentAppearance.objects.create(
        instance="0123456789abcdef", environment="production", color="purple", label="Prod"
    )
    assert env_appearance.bar().color == "teal"


def test_the_masker_drops_the_environment_rows():
    from core import maskcopy_fields as F

    assert "core.EnvironmentAppearance" in F.DROPPED
    assert "core.EnvironmentAppearance" in F.DROP_ORDER


def test_the_fingerprint_differs_by_server_and_environment(settings):
    settings.SECRET_KEY = "one"  # nosec B105 (a fictional test value)
    a = env_appearance.fingerprint("production")
    assert a != env_appearance.fingerprint("test")
    settings.SECRET_KEY = "two"  # nosec B105 (a fictional test value)
    assert a != env_appearance.fingerprint("production")
    assert "two" not in env_appearance.fingerprint("production")
