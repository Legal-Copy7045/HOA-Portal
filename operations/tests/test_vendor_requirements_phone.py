"""Vendor requirements and terms on a phone (0.47.0 simulation crawl, month 6):
with months of real data the manager's phone view was 545 px wider than the
screen. The grid now stacks on a phone (one card per kind of work, one line
per document with its name), and long citations and terms wrap."""

from __future__ import annotations

import html as htmllib
import re
from pathlib import Path

import pytest
from django.conf import settings as django_settings
from django.urls import reverse

from community.models import Role
from community.tests.factories import make_member
from operations import vendor_onboarding as vo
from operations.tests.vendor_helpers import enable

pytestmark = pytest.mark.django_db

LONG = ("Board resolution 2025-07 adopted at the open meeting " + "x" * 90)[:200]


@pytest.fixture
def w(settings):
    enable(settings)
    board = make_member(board=True)
    for row in vo.requirement_table()[:2]:
        for item in row["items"]:
            vo.set_requirement(
                vendor_type=row["type"],
                item=item["key"],
                required=True,
                citation=LONG,
                actor=board,
                request=None,
            )
    vo.save_terms(text="https://example.org/" + "t" * 150, citation=LONG, actor=board, request=None)
    return {"board": board, "manager": make_member(roles=[Role.MANAGER])}


@pytest.mark.parametrize("who", ["manager", "board"])
def test_the_requirements_grid_stacks_on_a_phone_with_each_document_named(client, w, who):
    client.force_login(w[who])
    html = client.get(reverse("vendor_requirements")).content.decode()
    (table,) = re.findall(r"<table[^>]*>", html)
    assert "stack-sm" in table and "data-wide" not in table
    body = html.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
    cells = re.findall(r"<td([^>]*)>", body)
    labels = {i.label for i in vo.ITEMS.values()}
    named = [re.search(r'data-label="([^"]+)"', c) for c in cells if "cell-title" not in c]
    assert named and all(m and htmllib.unescape(m.group(1)) in labels for m in named)
    assert LONG in html and 'class="small muted req-cite"' in html
    if who == "manager":  # read-only: the terms as text, which wraps
        assert 'class="small terms-text"' in html and "t" * 150 in html


def test_long_citations_and_terms_wrap_and_each_document_is_its_own_line():
    css = (Path(django_settings.BASE_DIR) / "static" / "css" / "site.css").read_text()
    assert ".req-grid .req-cite, .terms-text { overflow-wrap: anywhere; }" in css
    assert "table.stack-sm.req-grid td[data-label] { flex: 1 1 100%; }" in css
