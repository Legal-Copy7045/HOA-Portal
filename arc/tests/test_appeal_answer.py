"""An appeal's answer and due dates in plain sight (#722, D-OWNER-EASE)."""

from __future__ import annotations

import pytest
from django.urls import reverse

from arc import services
from arc.models import ArcState
from arc.tests import test_arc
from community import services as community
from community.tests.factories import days_ago, make_member
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db

w = test_arc.w
CITED = "Declaration Article VI"


def _decided_appeal(w, outcome, **extra):
    req = test_arc.submitted(w)
    services.decide(
        req, outcome=ArcState.DENIED, reasons="Too tall", citation=CITED, actor=w["reviewer"]
    )
    req.refresh_from_db()
    services.ARC.apply(req, "appeal", actor=w["owner"], note="We will move it back")
    req.refresh_from_db()
    services.decide_appeal(req, outcome=outcome, actor=w["board"], **extra)
    req = type(req).objects.unscoped("test").get(pk=req.pk)
    assert req.state == ArcState.APPEAL_DECIDED
    return req


@pytest.mark.parametrize(
    ("outcome", "extra", "label"),
    [
        (ArcState.DENIED, {"reasons": "Still too tall", "citation": CITED}, "Appeal denied"),
        (ArcState.APPROVED, {"reasons": "Like others nearby"}, "Appeal approved"),
        (
            ArcState.APPROVED_WITH_CONDITIONS,
            {"conditions": "Paint it brown", "reasons": "It fits then"},
            "Appeal approved with conditions",
        ),
    ],
    ids=["denied", "approved", "with_conditions"],
)
def test_a_decided_appeal_says_the_answer(client, w, outcome, extra, label):
    req = _decided_appeal(w, outcome, **extra)
    client.force_login(w["owner"])
    for url in (reverse("arc_detail", args=[req.pk]), reverse("arc_list") + "?mine=1"):
        text = client.get(url).content.decode()
        assert f"{label}</span>" in text, url
        tone = "danger" if outcome == ArcState.DENIED else "success"  # never a green refusal
        assert f'tone-{tone}">{label}</span>' in text, url


def test_a_due_date_shows_only_until_the_decision(client, w):
    req = test_arc.submitted(w)
    client.force_login(w["owner"])
    page = reverse("arc_detail", args=[req.pk])
    assert req.review_due_on and "Decision due" in client.get(page).content.decode()
    services.decide(
        req, outcome=ArcState.DENIED, reasons="Too tall", citation=CITED, actor=w["reviewer"]
    )
    assert "Decision due" not in client.get(page).content.decode()


def test_the_kinds_and_places_errors_are_read_out_with_their_group(client, w):
    client.force_login(w["owner"])
    text = client.post(reverse("arc_list") + "?mine=1&new=1", {"title": "Fence"}).content.decode()
    for name in ("project_types", "locations"):
        group = text.split(f'<fieldset id="id_{name}"', 1)[1].split("</fieldset>", 1)[0]
        assert f"id_{name}_error" in group.split(">", 1)[0]
        assert f'id="id_{name}_error"' in group


def test_a_former_owner_reads_the_answer_and_the_file_has_no_past_due_date(client, w):
    req = _decided_appeal(w, ArcState.DENIED, reasons="Still too tall", citation=CITED)
    client.force_login(w["board"])
    rows = client.get(reverse("arc_list") + "?show=all&export=csv").content.decode()
    (row,) = [line for line in rows.splitlines() if f"ARC-{req.pk}," in line]
    assert "Appeal denied" in row and str(req.review_due_on) not in row
    community.transfer_lot(
        lot=w["lot"],
        new_owners=[make_member().person],
        transfer_date=days_ago(0),
        actor=SYSTEM,
    )
    client.force_login(w["owner"])
    page = client.get(reverse("my_history")).content.decode()
    assert "Appeal denied</span>" in page and "Appeal decided" not in page
