"""Colour schemes (D182): a person's own mode and scheme, the site's default
scheme, the tab tint, and copy/restore safety."""

from __future__ import annotations

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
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
        reverse("appearance_save"), {"theme_mode": "dark", "color_scheme": "rose"}, follow=True
    )
    assert r.status_code == 200
    me.refresh_from_db(), other.refresh_from_db()
    assert (me.theme_mode, me.color_scheme) == ("dark", "rose")
    assert (other.theme_mode, other.color_scheme) == ("system", "")
    # The server draws it: no flash.
    tag = _html_tag(client.get(reverse("home"), follow=True))
    assert 'data-theme="dark"' in tag and 'data-scheme="rose"' in tag
    # Another login sees its own (production's default is Oak Green).
    client.force_login(other)
    tag = _html_tag(client.get(reverse("my_profile")))
    assert "data-theme" not in tag and 'data-scheme="oak"' in tag
    page = client.get(reverse("my_profile")).content.decode()
    assert 'value="system" data-preview-mode="system" checked' in page


def test_a_bad_choice_is_refused_and_changes_nothing(client):
    me = _member("owner")
    client.force_login(me)
    client.post(reverse("appearance_save"), {"theme_mode": "neon", "color_scheme": "rose"})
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
    appearance.set_personal(me, mode="light", scheme="creek")
    assert 'data-theme="light"' in _html_tag(client.get(reverse("my_profile")))


def test_every_scheme_can_be_chosen(client):
    me = _member("owner")
    client.force_login(me)
    for key in palettes.SCHEME_KEYS:
        client.post(reverse("appearance_save"), {"theme_mode": "system", "color_scheme": key})
        assert f'data-scheme="{key}"' in _html_tag(client.get(reverse("my_profile")))


# --- The site's default ---------------------------------------------------------------


def test_the_default_is_oak_green_on_production_and_blue_elsewhere(client, settings, monkeypatch):
    assert env_appearance.site_default() == "oak"
    assert 'data-scheme="oak"' in _html_tag(client.get(reverse("account_login")))
    monkeypatch.setattr("comms.testmail.active", lambda: True)
    env_appearance.clear_cache()
    assert env_appearance.site_default() == "creek"
    monkeypatch.undo()
    settings.ENVIRONMENT = "test"
    env_appearance.clear_cache()
    tag = _html_tag(client.get(reverse("account_login")))
    assert 'data-scheme="creek"' in tag and "data-theme" not in tag


def test_a_person_with_no_choice_sees_the_site_default_and_one_with_a_choice_keeps_it(
    client, testbox
):
    owner = _member("owner")
    client.force_login(owner)
    assert 'data-scheme="creek"' in _html_tag(client.get(reverse("my_profile")))
    appearance.set_personal(owner, mode="system", scheme="slate")
    assert 'data-scheme="slate"' in _html_tag(client.get(reverse("my_profile")))


def test_a_sysadmin_changes_this_sites_default_audited_by_name(client):
    admin = _member("sysadmin")
    client.force_login(admin)
    assert client.get(reverse("site_scheme")).status_code == 200
    r = client.post(reverse("site_scheme"), {"color_scheme": "walnut"})
    assert r.status_code == 302
    assert env_appearance.site_default() == "walnut"
    event = AuditEvent.objects.filter(action="core.site_scheme_changed").get()
    assert event.metadata == {
        "setting": "site_default_scheme",
        "environment": "production",
        "scheme": "walnut",
    }
    assert admin.email not in str(event.metadata)
    client.post(reverse("site_scheme"), {"color_scheme": "walnut"})  # unchanged: no new row
    assert AuditEvent.objects.filter(action="core.site_scheme_changed").count() == 1
    from django.test import Client

    assert 'data-scheme="walnut"' in _html_tag(Client().get(reverse("account_login")))
    # Back to the usual choice stores nothing special.
    client.post(reverse("site_scheme"), {"color_scheme": "oak"})
    assert env_appearance.settings_view()["is_default"]


def test_an_unknown_site_default_is_refused(client):
    client.force_login(_member("sysadmin"))
    client.post(reverse("site_scheme"), {"color_scheme": "nope"})
    assert env_appearance.site_default() == "oak"


@pytest.mark.parametrize("kind", ["owner", "board", "manager", "arc", "auditor"])
def test_only_a_sysadmin_changes_the_site_default(client, kind):
    client.force_login(_member(kind))
    assert client.get(reverse("site_scheme")).status_code in (403, 404)
    client.post(reverse("site_scheme"), {"color_scheme": "rose"})
    assert env_appearance.site_default() == "oak"
    with pytest.raises(PermissionDenied):
        env_appearance.save(scheme="rose", actor=_member(kind))


# --- The tab tint and the test banner -------------------------------------------------


def test_production_has_no_tint_and_no_banner(client):
    client.force_login(_member("owner"))
    page = client.get(reverse("my_profile")).content.decode()
    assert 'data-testid="test-env-banner"' not in page and "site-bar" not in page
    assert env_appearance.tint() == ""
    assert palettes.BY_KEY["oak"].swatch in page  # the toolbar follows the scheme


def test_the_development_site_tints_its_tab_amber(client, dev):
    me = _member("owner")
    appearance.set_personal(me, mode="system", scheme="rose")
    client.force_login(me)
    page = client.get(reverse("my_profile")).content.decode()
    amber = palettes.TAB_TINTS["development"]
    assert f'content="{amber}" media="(prefers-color-scheme: light)"' in page
    assert "site-bar" not in page  # no bar: nothing moves on the page
    assert reverse("scheme_favicon") + "?s=rose" in page
    icon = client.get(reverse("scheme_favicon"), {"s": "rose"}).content.decode()
    assert amber in icon and palettes.BY_KEY["rose"].swatch in icon


def test_the_test_box_keeps_its_red_banner_exactly_and_tints_its_tab(client, testbox):
    page = client.get(reverse("account_login")).content.decode()
    assert (
        '<div class="test-env-banner" role="status" data-testid="test-env-banner">'
        "<strong>TEST — not the live portal</strong> <span>Masked copy of production: every "
        "person here is fictional, email goes to the test inbox and nothing is charged."
        "</span></div>" in page
    )
    assert "site-bar" not in page
    assert palettes.TAB_TINTS["test"] in page


@pytest.mark.parametrize("scheme", palettes.SCHEME_KEYS)
def test_a_personal_choice_never_hides_the_tab_tint(client, testbox, scheme):
    me = _member("owner")
    appearance.set_personal(me, mode="dark", scheme=scheme)
    client.force_login(me)
    page = client.get(reverse("my_profile")).content.decode()
    assert palettes.TAB_TINTS["test"] in page and "TEST — not the live portal" in page


# --- Copies and restores keep the target's choice -------------------------------------


def test_a_copied_or_restored_database_keeps_the_target_sites_default(client, settings):
    """Production's row rides along in a database copy or a backup restore;
    the test box never reads it and keeps its own default."""
    from core.models import EnvironmentAppearance

    settings.SECRET_KEY = "production-server-secret"  # nosec B105 (a fictional test value)
    client.force_login(_member("sysadmin"))
    client.post(reverse("site_scheme"), {"color_scheme": "walnut"})
    assert env_appearance.site_default() == "walnut"
    production_rows = list(EnvironmentAppearance.objects.values())
    assert production_rows
    # The database is copied or restored onto the test box: the same rows, but
    # another server (its own secret) and environment.
    settings.ENVIRONMENT = "test"
    settings.SECRET_KEY = "test-box-server-secret"  # nosec B105 (a fictional test value)
    env_appearance.clear_cache()
    assert list(EnvironmentAppearance.objects.values()) == production_rows
    assert env_appearance.site_default() == "creek"
    assert env_appearance.settings_view()["current"] == "creek"
    # The same server restored in place keeps its own choice.
    settings.ENVIRONMENT = "production"
    settings.SECRET_KEY = "production-server-secret"  # nosec B105 (a fictional test value)
    env_appearance.clear_cache()
    assert env_appearance.site_default() == "walnut"


def test_the_test_boxs_own_row_is_not_changed_by_a_copy_of_production_rows(settings):
    from core.models import EnvironmentAppearance

    settings.ENVIRONMENT = "test"
    settings.SECRET_KEY = "test-box-server-secret"  # nosec B105 (a fictional test value)
    env_appearance.save(scheme="teal", actor=_member("sysadmin"))
    EnvironmentAppearance.objects.create(
        instance="0123456789abcdef", environment="production", scheme="rose"
    )
    env_appearance.clear_cache()
    assert env_appearance.site_default() == "teal"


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


def test_the_preview_reset_falls_back_to_the_sites_default(client, testbox):
    """0.86.0 release review (B9): the page carries the site's default scheme,
    and the chooser's reset returns to it (never a scheme called "community")."""
    from pathlib import Path

    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    page = client.get(reverse("my_profile")).content.decode()
    assert 'data-site-scheme="creek"' in page
    script = (Path(__file__).resolve().parents[2] / "static" / "js" / "appearance.js").read_text()
    assert 'root.getAttribute("data-site-scheme")' in script and '"community"' not in script
