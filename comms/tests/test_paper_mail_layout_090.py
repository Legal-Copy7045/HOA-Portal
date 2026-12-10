"""Paper mail batch page layout (owner request, 0.90.0): a one-line summary and
the way to send it first; with the print-and-mail service connected its send
box comes before everything else and "Or print and mail it yourself" is
collapsed; the homes list is collapsed with a filter. Layout only: every
action and permission as before. Fictional data only."""

from __future__ import annotations

import pytest
from django.urls import reverse
from django.utils import timezone

from comms.tests import test_print_mail as service_tests
from community.tests.factories import LotFactory, make_member
from core import features
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db

w = service_tests.w  # the print-mail tests' world (fake PostGrid, test mode)


def _page(client, user, mailing) -> str:
    client.force_login(user)
    response = client.get(reverse("paper_mail_detail", args=[mailing.pk]))
    assert response.status_code == 200
    return response.content.decode()


def test_the_send_box_comes_first_and_printing_yourself_is_collapsed(w, client):
    _, _, mailing = service_tests._case_copy(w)
    page = _page(client, w["board"], mailing)
    summary = page.index('data-testid="paper-summary"')
    send = page.index('data-testid="print-mail-service"')
    yourself = page.index('data-testid="print-yourself"')
    assert summary < send < yourself
    assert "Not mailed" in page[summary : summary + 400]
    assert "Send through the mail service (PostGrid)" in page and "Test mode" in page
    tag = page[yourself - 200 : yourself + 120]
    assert "Or print and mail it yourself" in page and " open" not in tag.split(">")[0]
    # Every action is still there.
    for action in (
        "paper_mail_send",
        "paper_mail_mark",
        "paper_mail_envelopes",
        "paper_mail_labels",
    ):
        assert reverse(action, args=[mailing.pk]) in page, action
    # The send button still works from here.
    response = client.post(
        reverse("paper_mail_send", args=[mailing.pk]), {"category": w["postage"].pk}
    )
    assert response.status_code == 302


def test_without_the_service_printing_yourself_is_open_and_first(w, client):
    _, _, mailing = service_tests._case_copy(w)
    features.set_feature("print_mail_service", False, actor=SYSTEM)
    page = _page(client, w["board"], mailing)
    assert 'data-testid="print-mail-service"' not in page
    start = page.index('id="print-yourself"')
    assert " open" in page[start : page.index(">", start)]
    assert "Print and mail it yourself" in page
    # Mark as mailed still works.
    response = client.post(
        reverse("paper_mail_mark", args=[mailing.pk]),
        {"mailed_on": timezone.localdate().isoformat()},
    )
    assert response.status_code == 302
    page = _page(client, w["board"], mailing)
    assert "Marked as mailed" in page


def test_owners_still_get_404(w, client):
    _, _, mailing = service_tests._case_copy(w)
    for who in (w["owner_a"], make_member(lots=[LotFactory()])):
        client.force_login(who)
        assert client.get(reverse("paper_mail_detail", args=[mailing.pk])).status_code in (403, 404)


def test_the_list_filter_script_is_there():
    from pathlib import Path

    js = (Path(__file__).resolve().parents[2] / "static/js/app.js").read_text()
    assert "[data-list-filter]" in js
