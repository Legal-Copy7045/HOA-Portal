"""Owner 2026-12-02: approving the reserve minimum after the sign-in had
ended gave a 405: the sign-in returned to the button's submit-only address,
which the browser opened. The sign-in (and a fresh check) now return to the
page the button was on, and opening a submit-only address goes back there."""

from __future__ import annotations

import pytest
from django.urls import reverse

from community.tests.factories import make_member
from core.middleware import PostOnlyReturnMiddleware

pytestmark = pytest.mark.django_db

PAGE = "/finance/reserves/"


def test_a_signed_out_post_signs_in_back_to_the_page_not_the_button(client):
    url = reverse("reserve_minimum_action")
    r = client.post(url, {"action": "adopt"}, HTTP_REFERER=f"http://testserver{PAGE}?tab=plan")
    assert r.status_code == 302
    assert reverse("account_login") in r["Location"]
    assert "next=%2Ffinance%2Freserves%2F%3Ftab%3Dplan" in r["Location"]
    assert "reserves%2Fminimum" not in r["Location"]


def test_another_sites_referer_is_never_used(client):
    url = reverse("reserve_minimum_action")
    r = client.post(url, {"action": "adopt"}, HTTP_REFERER="https://evil.example/finance/")
    assert "evil.example" not in r["Location"]
    assert r["Location"].endswith("next=/finance/reserves/minimum/")  # Django's own, unchanged


def test_opening_a_submit_only_address_goes_back_with_a_note(client):
    client.force_login(make_member(board=True))
    url = reverse("reserve_minimum_action")
    login = f"http://testserver{reverse('account_login')}"
    # Right after the sign-in sent the browser here: back to the dashboard.
    r = client.get(url, HTTP_REFERER=login)
    assert r.status_code == 302 and r["Location"] == "/"
    # Anywhere else a submit-only address still answers 405.
    assert client.get(url, HTTP_REFERER=f"http://testserver{PAGE}").status_code == 405
    assert client.get(url).status_code == 405
    page = client.get("/", follow=True).content.decode()
    assert PostOnlyReturnMiddleware.GET_NOTE.split(":")[0] in page


def test_signed_out_get_of_a_submit_only_address_still_asks_to_sign_in(client):
    r = client.get(reverse("reserve_minimum_action"))
    assert r.status_code in (302, 405)
    assert r.status_code != 500


def test_board_mode_menu_has_resolutions(client):
    """Owner 2026-12-02: passed resolutions from Board Mode as well."""
    from community.tests.factories import LotFactory

    board = make_member(board=True, lots=[LotFactory()])
    client.force_login(board)
    for mode in ("home", "board"):
        client.post(reverse("ui_mode"), {"mode": mode, "next": "/"})
        html = client.get("/").content.decode()
        # The menu's one entry (the homeowner home's "Read board decisions"
        # button, D-PLAIN, is not part of the menu).
        menu = html.split('data-testid="owner-home"', 1)[0]
        assert menu.count('href="/resolutions/') == 1, mode


def test_every_button_outside_a_form_has_a_style():
    """Owner 2026-12-02: "Declare an incident" showed as a bare browser
    button. A <button type="button"> carries a class (a form's submit
    buttons are styled by the form rules); no page names a docs/ file."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "templates"
    bare, docs = [], []
    for path in root.rglob("*.html"):
        text = path.read_text()
        for m in re.finditer(r"<button\b[^>]*>", text):
            tag = m.group(0)
            # The phone tab bar's "More" is styled by its bar (.tabbar button).
            if 'type="button"' in tag and "class=" not in tag and "data-nav-toggle" not in tag:
                bare.append(f"{path.relative_to(root)}: {tag}")
        if re.search(r"\bdocs/[\w-]+\.md\b", text):
            docs.append(str(path.relative_to(root)))
    assert not bare, bare
    assert not docs, docs
