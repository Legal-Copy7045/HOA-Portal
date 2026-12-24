"""Hand-off notices added with the 0.88.0 end-to-end flows (owner 2026-12-08):
the claimant hears of their claim's decision and payment, the person who sent
a vendor its link hears it is active, and the board's vendor email states the
approval rule's count, not a fixed two."""

from types import SimpleNamespace
from unittest import mock

import pytest
from django.core import mail

from community.tests.factories import make_member
from operations import reimbursements as rb
from operations import vendor_onboarding as vo

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("what", "words"),
    [("approved", "approved"), ("declined", "Too late"), ("paid", "was paid")],
)
def test_the_claimant_is_emailed_each_outcome(django_capture_on_commit_callbacks, what, words):
    claimant = make_member(email="claimant@example.com")
    claim = SimpleNamespace(
        pk=41, amount_cents=1800, claimant_id=claimant.person.pk, request_id=None
    )
    with django_capture_on_commit_callbacks(execute=True):
        rb.tell_claimant(claim, what, "Too late")
    (message,) = mail.outbox
    assert message.to == ["claimant@example.com"]
    assert words in message.body and "$18.00" in message.body
    assert "/reimbursements/41/" in message.body


def test_a_claimant_without_an_active_login_gets_nothing(django_capture_on_commit_callbacks):
    claimant = make_member(email="gone@example.com")
    claimant.is_active = False
    claimant.save(update_fields=["is_active"])
    claim = SimpleNamespace(
        pk=42, amount_cents=100, claimant_id=claimant.person.pk, request_id=None
    )
    with django_capture_on_commit_callbacks(execute=True):
        rb.tell_claimant(claim, "paid")
    assert mail.outbox == []


@pytest.mark.parametrize(
    ("needed", "words"),
    [(1, "a board member needs to approve it"), (2, "two board members need to approve it")],
)
def test_the_board_email_states_the_rules_count(needed, words):
    with mock.patch.object(vo, "approvals_needed", return_value=needed):
        assert vo._approvers_words() == words


def test_whoever_sent_the_link_hears_the_vendor_is_active(django_capture_on_commit_callbacks):
    inviter = make_member(email="inviter@example.com")
    rnd = SimpleNamespace(pk=7, created_by_id=inviter.pk)
    vendor = SimpleNamespace(name="Creek Masonry (test)")
    with django_capture_on_commit_callbacks(execute=True):
        vo._tell_inviter_activated(rnd, vendor)
    (message,) = mail.outbox
    assert message.to == ["inviter@example.com"]
    assert "Creek Masonry (test) is now an active vendor" in message.subject
    assert "TIN" not in message.body  # nothing about tax or bank details
