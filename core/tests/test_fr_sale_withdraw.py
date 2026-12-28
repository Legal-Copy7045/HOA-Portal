"""Review 2026-12-28 (D2): the buyer cannot withdraw the architectural request the seller
filed after the deed's date, before the sale was recorded: it is not theirs (404)."""

import pytest
from django.urls import reverse

from arc.models import ArcRequest
from core.tests.test_fr_sale_records import _sale

pytestmark = pytest.mark.django_db


def test_the_buyer_cannot_withdraw_the_sellers_request(client):
    _seller, buyer, _old, gap, _new = _sale(True, with_gap=True)
    client.force_login(buyer)
    before = ArcRequest.objects.unscoped("t").get(pk=gap["arc"].pk).state
    r = client.post(reverse("arc_action", args=[gap["arc"].pk, "withdraw"]), {"note": "x"})
    after = ArcRequest.objects.unscoped("t").get(pk=gap["arc"].pk).state
    assert r.status_code == 404 and after == before, (r.status_code, before, after)
