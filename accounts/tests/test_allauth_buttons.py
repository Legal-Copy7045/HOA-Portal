"""0.119.0 (owner 2026-12-16, "edit and remove look to be the same because the
underline covers both"): the passkey list's Edit and Remove are two portal
buttons set apart, and allauth's own button element renders links as portal
buttons, so two links never read as one underlined run of text."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.conf import settings
from django.template import Context, Template
from django.template.base import Origin
from django.urls import reverse

pytestmark = pytest.mark.django_db


def _render(source: str) -> str:
    """allauth's element tag needs a template name (its origin)."""
    origin = Origin(name="test.html", template_name="test.html")
    return Template(source, origin=origin).render(Context({}))


def _signed_in_with_two_passkeys(client):
    from allauth.mfa.models import Authenticator

    from community.tests.factories import LotFactory, make_member

    user = make_member(lots=[LotFactory()], mfa=False)
    keys = [
        Authenticator.objects.create(
            user=user, type=Authenticator.Type.WEBAUTHN, data={"name": name}
        )
        for name in ("Phone", "Laptop")
    ]
    client.force_login(user)
    return keys


def test_edit_and_remove_are_separate_buttons_in_an_actions_cell(client):
    keys = _signed_in_with_two_passkeys(client)
    page = client.get(reverse("mfa_list_webauthn")).content.decode()
    cells = re.findall(r'<td class="actions" data-testid="passkey-actions">(.*?)</td>', page, re.S)
    assert len(cells) == 2
    edit = reverse("mfa_edit_webauthn", kwargs={"pk": keys[0].pk})
    remove = reverse("mfa_remove_webauthn", kwargs={"pk": keys[0].pk})
    assert f'<a class="btn secondary small" href="{edit}">Edit</a>' in cells[0]
    assert f'<a class="btn danger small" href="{remove}">Remove</a>' in cells[0]
    # td.actions spaces neighbouring buttons (site.css), like every other row.
    css = (Path(settings.BASE_DIR) / "static/css/site.css").read_text()
    assert "#main td.actions > :is(form, a, button) + :is(form, a, button)" in css
    assert 'class="btn" href="' + reverse("mfa_add_webauthn") + '"' in page


@pytest.mark.parametrize(
    ("tags", "href", "expected"),
    [
        ("primary,outline", "/x/", '<a href="/x/" class="btn secondary">'),
        ("mfa,authenticator,danger,delete,tool", "/x/", '<a href="/x/" class="btn danger small">'),
        ("mfa,authenticator,edit,tool", "/x/", '<a href="/x/" class="btn secondary small">'),
        ("link,mfa,cancel", "", '<button class="link" type="submit">'),
        ("primary,mfa,login", "", '<button class="" type="submit">'),
    ],
    ids=["outline-link", "remove-link", "edit-link", "cancel-text-link", "submit"],
)
def test_allauths_button_element_uses_the_portals_button_classes(tags, href, expected):
    attrs = f'href="{href}"' if href else 'type="submit"'
    html = _render(
        "{% load allauth %}{% element button " + attrs + ' tags="' + tags + '" %}Go{% endelement %}'
    )
    assert expected in " ".join(html.split()), html


def test_a_button_group_sets_its_buttons_apart():
    html = _render(
        '{% load allauth %}{% element button_group %}{% element button href="/a/" %}A'
        '{% endelement %}{% element button href="/b/" %}B{% endelement %}{% endelement %}'
    )
    assert html.strip().startswith('<div class="form-actions">')
    assert html.count('class="btn secondary"') == 2
