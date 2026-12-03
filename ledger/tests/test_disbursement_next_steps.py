# ruff: noqa: F811  (the shared fixture ``w`` is imported from test_disbursements)
"""Disbursements (owner's report, 0.48.0): "Show the split doesn't do
anything, and there's nothing to move it forward."

Cause: a problem with the split as a whole (e.g. nobody paid assessments in
the chosen fiscal year, the default share-paid rule, D67) was added as a
whole-form error, which the page never rendered, and the split asked for the
board resolution first; the page came back unchanged. Now the error shows,
the split needs only the total and the year, and every state of a
disbursement says what happens next and whose step it is, with the stage
strip (D99) covering checks issued but not cleared."""

from __future__ import annotations

import pytest
from django.urls import reverse
from django.utils import timezone

from ledger import disbursements as disb
from ledger.models import DisbursementBatch
from ledger.tests.test_disbursements import (  # noqa: F401  (the fixture)
    _approved_refund,
    _declaration_rules,
    _surplus,
    w,
)

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()


def _page(client, batch):
    return client.get(reverse("disbursement_detail", args=[batch.pk])).content.decode()


def _next(page: str) -> str:
    at = page.index('data-testid="next-step"')
    return page[at : page.index("</div>", at)]


def test_show_the_split_works_without_a_resolution(w, client):
    client.force_login(w["board"])
    data = {"kind": "surplus", "total_cents": "10.03", "year": "2026", "action": "preview"}
    page = client.post(reverse("disbursement_new"), data).content.decode()
    assert 'id="split"' in page and "The split" in page
    assert "Propose this distribution" in page
    assert not DisbursementBatch.objects.exists()
    # Proposing still needs the resolution.
    page = client.post(reverse("disbursement_new"), {**data, "action": "propose"})
    assert page.status_code == 200 and "Choose the board resolution" in page.content.decode()
    assert not DisbursementBatch.objects.exists()


def test_a_problem_with_the_split_is_shown(w, client):
    _declaration_rules()  # share paid: nobody paid in 2001
    client.force_login(w["board"])
    data = {"kind": "surplus", "total_cents": "10.00", "year": "2001", "action": "preview"}
    page = client.post(reverse("disbursement_new"), data).content.decode()
    assert 'data-testid="split-error"' in page
    assert "Nobody paid assessments in that fiscal year" in page
    assert 'value="propose"' not in page


def test_the_form_returns_to_the_split(w, client):
    client.force_login(w["board"])
    page = client.get(reverse("disbursement_new") + "?kind=surplus").content.decode()
    assert "?kind=surplus#split" in page


def test_waiting_for_approval_says_whose_step_it_is(w, client):
    batch = _surplus(w, actor=w["board"])
    client.force_login(w["board"])  # the proposer
    text = _next(_page(client, batch))
    assert "You proposed it" in text and "approval" in text
    client.force_login(w["board_owner"])  # another board member decides
    text = _next(_page(client, batch))
    assert "Your next step" in text and "approve or decline" in text
    client.force_login(w["manager"])
    assert "waits for" in _next(_page(client, batch))


def test_owners_cannot_see_the_page(w, client):
    batch = _surplus(w)
    client.force_login(w["owners"][0])
    assert client.get(reverse("disbursement_detail", args=[batch.pk])).status_code == 403


def test_checks_to_write_then_to_clear_then_done(w, client):
    _old, batch = _approved_refund(w)
    client.force_login(w["manager"])
    page = _page(client, batch)
    # WD-BOARD-031 (0.68.0): no doubled "Your next step: Your step:".
    assert "Your next step:</strong> Write the 1 check" in _next(page)
    assert "Your step:" not in _next(page) and 'href="#write-checks"' in page
    client.force_login(w["owners"][1])
    assert client.get(reverse("disbursement_detail", args=[batch.pk])).status_code == 403
    (check,) = disb.issue_checks(batch, first_number="2001", issued_on=TODAY, actor=w["manager"])
    client.force_login(w["manager"])
    page = _page(client, batch)
    assert "Mark each of the 1 outstanding check" in _next(page)
    assert "Checks issued" in page  # the stage strip has the step
    disb.mark_cleared(check, on=TODAY, actor=w["manager"])
    page = _page(client, batch)
    assert "Done" in _next(page) and "Nothing more to do" in _next(page)


def test_a_declined_one_says_it_is_closed(w, client):
    batch = _surplus(w)
    disb.decline(batch, note="Wrong year", actor=w["board"])
    client.force_login(w["board"])
    assert "Declined" in _next(_page(client, batch))


def test_the_list_shows_the_next_step(w, client):
    _surplus(w)
    client.force_login(w["board"])
    page = client.get(reverse("disbursements")).content.decode()
    assert "Next: the board approves or declines" in page


def test_the_stage_path_knows_the_issued_state():
    from core import workflow

    workflow.stages_for(DisbursementBatch())
    assert "issued" in workflow.STAGES["ledger.disbursementbatch"].known_states()


def test_a_voided_check_says_so_and_names_people_and_asks_the_date_once(w, client):
    """WD-BOARD-031 / WP-BOARD-016 (0.68.0)."""
    _old, batch = _approved_refund(w)
    (check,) = disb.issue_checks(batch, first_number="5003", issued_on=TODAY, actor=w["manager"])
    disb.void_check(check, reason="Misprinted", actor=w["board"])
    client.force_login(w["manager"])
    page = _page(client, batch)
    assert "Check #5003 was voided: write a new check" in _next(page)
    assert 'data-testid="voided-why"' in page and "New check to write" in page
    # Names, never login emails, in the approval lines.
    assert batch.proposed_by.email not in page
    # One "Date on the checks": the print button posts the issue form's date.
    assert page.count("Date on the checks") == 1
    assert 'data-testid="print-checks"' in page
    response = client.post(
        reverse("disbursement_checks_pdf", args=[batch.pk]),
        {"issued_on": TODAY.isoformat(), "first_number": "5004"},
    )
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    client.force_login(w["owners"][1])
    assert (
        client.post(
            reverse("disbursement_checks_pdf", args=[batch.pk]), {"issued_on": "2026-01-01"}
        ).status_code
        == 403
    )
