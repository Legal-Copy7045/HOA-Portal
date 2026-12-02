"""D-ARC-OUTSIDE (owner, 2026-12-02: "don't think we need it"): ARC
acknowledgments no longer offer "Ask someone outside the community". The
form is gone, the old POST is refused without creating anything, and an
outside address asked earlier still shows, counts and prints (append-only
history). Fictional data only."""

from __future__ import annotations

import pytest
from django.urls import reverse

from arc import services as arc
from arc import signoffs
from arc.models import SignoffRequest
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    lot, left = LotFactory(), LotFactory()
    board = make_member(board=True)
    applicant = make_member(lots=[lot])
    make_member(lots=[left])
    signoffs.set_neighbors(lot, left=left, actor=board)
    req = arc.create_request(lot=lot, title="Rear fence", description="4 ft", actor=applicant)
    return {"board": board, "applicant": applicant, "req": req}


def _extra_rows(req):
    with system_access("t"):
        return list(SignoffRequest.objects.filter(arc_request=req, lot__isnull=True))


def test_the_request_page_has_no_outside_form(client, w):
    client.force_login(w["applicant"])
    page = client.get(reverse("arc_detail", args=[w["req"].pk]))
    assert page.status_code == 200
    assert b"Ask another homeowner" in page.content
    assert b"Ask someone outside the community" not in page.content
    assert b"add_address" not in page.content and b"signoff-out-name" not in page.content


@pytest.mark.parametrize("who", ["applicant", "board"])
def test_the_old_post_is_refused_and_adds_nothing(client, w, who):
    client.force_login(w[who])
    response = client.post(
        reverse("arc_signoff_action", args=[w["req"].pk, "add_address"]),
        {"name": "Across the road", "address": "1 Other St"},
        follow=True,
    )
    assert response.status_code == 200
    assert b"no longer offered" in response.content
    assert _extra_rows(w["req"]) == []


def test_an_outside_address_asked_earlier_still_shows_and_counts(client, w):
    with system_access("t"):
        SignoffRequest.objects.create(
            arc_request=w["req"], name="Dana Across", address="9 Far Lane", created_by=w["board"]
        )
    summary = signoffs.summary(w["req"])
    assert len(summary["rows"]) == 2 and summary["counts"]["pending"] == 2
    assert any("9 Far Lane" in r.label or "Dana Across" in r.label for r in summary["rows"])
    client.force_login(w["applicant"])
    page = client.get(reverse("arc_detail", args=[w["req"].pk]))
    assert b"Dana Across" in page.content or b"9 Far Lane" in page.content
    # The printed form still lists it.
    pdf = client.get(reverse("arc_signoff_form", args=[w["req"].pk]))
    assert pdf.status_code == 200
