"""Catch-up #590 point 17: who counts as able to approve a vendor. Fictional data only."""

from __future__ import annotations

import pytest

from accounts import suspension
from operations import vendor_onboarding as vo
from operations.tests import test_vendor_not_added as adding
from operations.tests.test_vendor_not_added import _added, fresh_request

pytestmark = pytest.mark.django_db

w = adding.w


def test_a_login_removed_for_good_no_longer_counts_as_able(w):
    rnd = vo.submit_without_form(_added(w["b1"]), vendor_type="online", actor=w["b2"])
    suspension.suspend(w["b3"], actor=w["b1"], reason="misuse", request=fresh_request(w["b1"]))
    assert "You added this vendor" in vo.approval_refusal(rnd, w["b1"])
    proposal = suspension.propose_removal(
        w["b3"], actor=w["b1"], reason="misuse", request=fresh_request(w["b1"])
    )
    suspension.decide_removal(
        proposal, decision="approve", actor=w["b2"], request=fresh_request(w["b2"])
    )
    assert vo.approval_refusal(rnd, w["b1"]) is None
