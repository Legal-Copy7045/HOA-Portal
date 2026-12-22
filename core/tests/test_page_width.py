"""One page width everywhere (owner 2026-12-12: "just make it consistent across all pages").

Every signed-in page is up to 1440 px wide, so the frame never jumps between pages; only the
sign-in steps (the allauth layout) are narrow. No template sets its own page width, and no
style rule gives one page's main area another width. The menu is wide enough that no item
wraps (the walkthrough checks each one: regression/walk_rules.js navWraps)."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CSS = (ROOT / "static" / "css" / "site.css").read_text(encoding="utf-8")


def test_the_page_is_1440_px_wide_and_the_menu_290():
    assert re.search(r"^\.content \{[^}]*max-width: 1440px;", CSS, re.M)
    assert "--sidebar: 290px;" in CSS


def test_no_style_rule_gives_a_page_its_own_width():
    # Any rule on .content with a modifier, or on #main, that sets a max-width other than the
    # sign-in layout's .content.narrow.
    rules = re.findall(r"([^{}]*)\{([^}]*)\}", CSS)
    own = []
    for selector, body in rules:
        sel = selector.strip()
        if "max-width" not in body or sel.startswith("@"):
            continue
        for part in sel.split(","):
            part = part.strip()
            if (
                re.fullmatch(r"(main)?\.content\.[\w-]+|#main(\.[\w-]+)*", part)
                and part != ".content.narrow"
            ):
                own.append(part)
    assert own == [], f"a page width of its own: {own}"


def test_only_the_sign_in_layout_sets_the_page_class():
    found = {}
    for path in (ROOT / "templates").rglob("*.html"):
        text = path.read_text(encoding="utf-8")
        for value in re.findall(r"{%\s*block content_class\s*%}(.*?){%\s*endblock", text):
            if value.strip():
                found[str(path.relative_to(ROOT))] = value.strip()
    assert found == {
        "templates/allauth/layouts/base.html": "narrow",
        # Signed-in account pages: normal width, narrow only as first-time setup steps.
        "templates/allauth/layouts/manage.html": "{% if signin_setup %}narrow{% endif %}",
    }


def test_signed_in_security_pages_use_the_normal_width():
    # Owner 2026-12-22 (Sign-in and security was 760 px): the signed-in account pages
    # extend the manage layout, never the sign-in steps' narrow one.
    for name in (
        "mfa/index.html",
        "mfa/totp/activate_form.html",
        "mfa/webauthn/add_form.html",
        "mfa/recovery_codes/index.html",
        "accounts/phone_setup.html",
        "accounts/phone_confirm.html",
        "accounts/phone_reconfirm.html",
    ):
        text = (ROOT / "templates" / name).read_text(encoding="utf-8")
        assert '{% extends "allauth/layouts/manage.html" %}' in text, name


@pytest.mark.django_db
def test_sign_in_and_security_renders_at_the_normal_width(client):
    from django.urls import reverse

    from community.tests.factories import make_member

    member = make_member(board=True)
    client.force_login(member)
    response = client.get(reverse("mfa_index"))
    assert response.status_code == 200
    main = re.search(r'<main id="main" class="([^"]*)"', response.content.decode())
    assert main and "narrow" not in main.group(1).split()


def test_long_running_text_keeps_a_readable_line():
    assert (
        "> p:where(:not(.alert, .status, .actions, .form-actions)), "
        ".page-head .subtitle { max-width: 90ch; }" in CSS
    )


def test_menu_section_headings_use_an_ampersand():
    from core import navigation

    src = Path(navigation.__file__).read_text(encoding="utf-8")
    for label in ("Publish & decide", "Property & vendors", "Votes & meetings"):
        assert f'"{label}"' in src
    for old in ("Publish and decide", "Property and vendors", "Votes and meetings"):
        assert f'"{old}"' not in src
