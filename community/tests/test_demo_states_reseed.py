"""A reseed that keeps the board's settings (D-RESEED) seeds the 0.98.0 demo
states without undoing those settings or stopping part-way (0.98.0 review
BUG-001, BUG-002)."""

from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest

from community import demo, lot_map
from community.demo.states import lot_map as lot_map_state
from community.demo.states import statute as statute_state
from community.models import LotMapSettings

pytestmark = pytest.mark.django_db


def _ctx(user):
    return SimpleNamespace(u=lambda _name: user)


def test_a_kept_board_street_names_survive_a_reseed():
    from community.tests.factories import make_member

    board = make_member(board=True)
    lot_map.save_street_names({"loop": "Board Named Road (fictional)"}, actor=board)
    with demo.kept_config():
        lot_map_state.seed(_ctx(board))
    assert lot_map.street_names()["loop"] == "Board Named Road (fictional)"
    assert LotMapSettings.objects.count() == 1


def test_a_fresh_seed_names_the_demo_streets():
    from community.tests.factories import make_member

    board = make_member(board=True)
    lot_map_state.seed(_ctx(board))
    assert lot_map.street_names()["loop"] == lot_map_state.STREETS["loop"]


def test_the_recording_is_added_only_where_the_rule_allows_it():
    """A kept "recordings not allowed" rule would make add_recording refuse
    after the database was emptied, leaving the reseed half done."""
    src = inspect.getsource(statute_state)
    guard = src.index("if statute_rules.may_record(held):")
    assert guard < src.index("statute_rules.add_recording(held")
    assert src.count("statute_rules.add_recording(") == 1
