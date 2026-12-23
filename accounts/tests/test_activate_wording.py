"""Owners activate an account that already exists; they never sign up or
create one (D-ACTIVATE, owner 2026-12-23)."""

from __future__ import annotations

import re
from pathlib import Path

from django.conf import settings

OLD = re.compile(
    r"creat(e|ing) (your|an) account|(make|making) (your|my|an) account|sign(ing)?[- ]up|signed up"
    r"|invite code|set(ting)? up (an|their|their own) account",
    re.IGNORECASE,
)
FOLDERS = ("templates/account", "templates/payments/guest", "templates/community/owner_setup")


def test_the_pages_owners_activate_on_never_say_sign_up():
    base = Path(settings.BASE_DIR)
    files = [path for folder in FOLDERS for path in (base / folder).rglob("*.html")]
    files += sorted((base / "templates/accounts").glob("invite_*.html"))
    files += [
        base / "templates/accounts/not_me.html",
        base / "templates/partials/clarity_note.html",
    ]
    assert len(files) > 20
    for path in files:
        text = re.sub(r"\{#.*?#\}", "", path.read_text(encoding="utf-8"), flags=re.DOTALL)
        text = re.sub(r"\{%.*?%\}|<[^>]*>", " ", text, flags=re.DOTALL)
        found = OLD.search(text)
        assert found is None, f"{path.relative_to(base)}: {found and found.group(0)}"


def test_letters_and_forms_to_a_home_without_a_login_say_activate():
    from arc import paper
    from community import owner_setup_views
    from core import pdf
    from governance import paper_voting, window

    for module in (paper, pdf, owner_setup_views, paper_voting, window):
        text = Path(module.__file__).read_text(encoding="utf-8")
        assert OLD.search(text) is None and "activat" in text, module.__name__
