"""Catch-up #618 point 3: a purchase its recorder may finish alone. Fictional data only."""

from __future__ import annotations

import pytest

from core import setup_mode
from ledger import investments as inv
from ledger.tests import test_investments as investing
from ledger.tests.test_investments import _buy

pytestmark = pytest.mark.django_db

w = investing.w


def test_a_purchase_its_recorder_may_finish_alone_is_in_their_my_items(w):
    _buy(w)
    (recorder,) = {i.recorded_by for i in inv.pending()}

    def decide():
        return [i for i in inv.board_items(recorder) if i.action_label == "Decide"]

    assert not decide()  # another board member's
    setup_mode.start(reason="fresh install")
    (item,) = decide()
    assert "you recorded it and may finish it alone" in item.detail
