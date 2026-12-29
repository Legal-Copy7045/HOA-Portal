"""The daily return sweep goes on past one request that raises: its own
changes are rolled back, the other requests still go back to their owners, and
the job fails at its end so System status shows it. Fictional data only."""

import pytest

from arc import services
from arc.tests.test_two_votes_send_back import in_review, w  # noqa: F401

pytestmark = pytest.mark.django_db


def test_one_request_that_raises_does_not_stop_the_return_sweep(w, monkeypatch, caplog):  # noqa: F811
    first = in_review(w)
    second = in_review(w)
    assert first.pk != second.pk
    seen = []

    def fake(req, stage, need, *, actor):
        seen.append(req.pk)
        if req.pk == first.pk:
            raise RuntimeError("Pat Example, 12 Sample Lane")
        return object()

    monkeypatch.setattr(services, "_return_if_enough", fake)
    with caplog.at_level("ERROR", logger="arc.services"), pytest.raises(RuntimeError):
        services.settle_returns()
    assert sorted(seen) == sorted([first.pk, second.pk])
    said = " ".join(str(r.__dict__) for r in caplog.records)
    assert "RuntimeError" in said and "Pat Example" not in said
