"""``core.tolerance``: percent, dollars or both, the smaller counting."""

import pytest

from core.tolerance import Tolerance


@pytest.mark.parametrize(
    ("percent", "cents", "room"),
    [(None, None, 0), (10, None, 5000), (None, 2000, 2000), (10, 2000, 2000), (1, 2000, 500)],
)
def test_the_smaller_of_the_two_counts(percent, cents, room):
    t = Tolerance(percent, cents)
    assert t.room(50_000) == room
    assert t.allows(50_000, 50_000 + room) and t.allows(50_000, 50_000 - room)
    assert not t.allows(50_000, 50_001 + room) and not t.allows(50_000, 49_999 - room)


def test_a_part_of_a_cent_is_never_rounded_up():
    assert Tolerance(percent=5).room(1_019) == 50


def test_it_is_never_negative():
    with pytest.raises(ValueError, match="negative"):
        Tolerance(percent=-1)
