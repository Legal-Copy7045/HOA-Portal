"""Catch-up #592, #616, #619 and #640: the AI key, the restart warning and refunds.
Fictional data only."""

from __future__ import annotations

import io
import urllib.error
from unittest import mock

import pytest

from core import ai
from core.tests.test_busy import _uses, admin, owner, recording  # noqa: F401
from core.tests.test_catch_up_part36_scripts import POC, _bash, token  # noqa: F401

pytestmark = pytest.mark.django_db


# --- The AI key ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "code"),
    [(b'{"error":{"details":[{"reason":"API_KEY_INVALID"}]}}', 401), (b'{"error":{}}', 400)],
)
def test_a_deleted_key_is_a_refused_key_not_a_bad_file(monkeypatch, body, code):
    def refuse(*args, **kw):
        raise urllib.error.HTTPError("https://example.invalid", 400, "no", {}, io.BytesIO(body))

    monkeypatch.setattr(ai, "_post_once", refuse)
    with pytest.raises(urllib.error.HTTPError) as got:
        ai._post_with_retries("test-model", b"{}", "test-key-not-real", 5)
    assert got.value.code == code


# --- The warning before a restart ----------------------------------------------------------------


def test_a_difference_back_the_same_day_is_a_new_item(monkeypatch):
    from core.scoping import system_access
    from payments import sync
    from payments.models import AlertKind, PaymentAlert

    problem = {"code": "payout_does_not_add_up", "id": "po_1"}
    found = [problem]
    config = mock.Mock(available=True, livemode=False)
    monkeypatch.setattr(sync, "config", lambda: config)
    monkeypatch.setattr("payments.providers.config", lambda: config)
    monkeypatch.setattr(sync, "check_payouts_against_bank", lambda payouts: list(found))
    monkeypatch.setattr(sync, "_email_board_and_sysadmins", lambda count: None)

    def open_items():
        with system_access("t"):
            rows = PaymentAlert.objects.filter(kind=AlertKind.RECONCILIATION)
            return rows.filter(resolved_at__isnull=True).count(), rows.count()

    with system_access("t"):
        sync.reconcile()
        sync.reconcile()
    assert open_items() == (1, 1)  # still the same one
    found.clear()
    with system_access("t"):
        sync.reconcile()
    assert open_items() == (0, 1)
    found.append(problem)
    with system_access("t"):
        sync.reconcile()
    assert open_items() == (1, 2)
