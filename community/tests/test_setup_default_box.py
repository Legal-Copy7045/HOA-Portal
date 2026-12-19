"""Owner 2026-12-19 (screenshot of Community setup > Help assistant): the faint "Default: N" note
was drawn on top of the "Use the default (N)" tick box on every setting. The value column is a
three-row subgrid (label, box, the rest), so the note and the tick box must be ONE item in the
third row, not two items fighting over it."""

from __future__ import annotations

import re

import pytest
from django.urls import reverse

from community import setup
from community.tests.factories import LotFactory, make_member

pytestmark = pytest.mark.django_db


@pytest.fixture
def board(client):
    user = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    client.force_login(user)
    return user


def _value_columns(page: str) -> list[str]:
    return re.findall(
        r'<div class="setup-row-value">(.*?)</div>\s*<div class="setup-row-citation">', page, re.S
    )


@pytest.mark.parametrize("step", [s.key for s in setup.STEPS if s.groups])
def test_the_default_note_and_its_tick_box_are_one_item_on_every_step(client, board, step):
    response = client.get(reverse("setup_step", args=[step]))
    if response.status_code != 200:
        pytest.fail(f"{step}: {response.status_code}")
    for column in _value_columns(response.content.decode()):
        if "data-default" not in column and "setup-use-default" not in column:
            continue
        box = re.search(r'<div class="setup-default-box">(.*)</div>\s*$', column.strip(), re.S)
        assert box, f"{step}: the default note is not wrapped"
        inside = box.group(1)
        assert "data-default" in inside
        before = column[: column.index('<div class="setup-default-box">')]
        assert "setup-use-default" not in before and "data-default" not in before


def test_the_help_assistant_step_shows_each_default_once_beside_its_tick_box(client, board):
    from core import features
    from core.policy import SYSTEM

    features.set_feature("help_assistant", True, actor=SYSTEM)
    page = client.get(reverse("setup_step", args=["help_assistant"])).content.decode()
    columns = [c for c in _value_columns(page) if "setup-use-default" in c]
    assert columns, "no Use the default boxes on the Help assistant step"
    for column in columns:
        assert column.count('<div class="setup-default-box">') == 1


def test_the_stylesheet_keeps_the_box_a_single_stacked_item():
    from pathlib import Path

    from django.conf import settings

    css = (Path(settings.BASE_DIR) / "static" / "css" / "site.css").read_text()
    rule = re.search(r"\.setup-default-box \{([^}]*)\}", css)
    # A plain block (no one-off flex, 0.142.0 layout guard): the note (a paragraph) and the
    # tick box (a flex label, block-level) stack inside it.
    assert rule and "grid" not in rule.group(1) and "row" not in rule.group(1)
