"""The year-end package is built on the worker (owner 2026-12-04): the
press queues it, the statements page shows its steps, a double press is one
build, a failure is plain words, a restart part way asks for a new press,
and only the board and the auditor (books.package) build it or watch it."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from core import background
from core.models import BackgroundRun
from ledger.books import package
from ledger.models import YearEndPackage
from ledger.tests.test_books import fy, w  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db


def _post(client, press="p1"):
    return client.post(reverse("year_end_package"), {"year": "2025", "run_token": press})


def test_the_press_queues_the_build_and_the_page_shows_it(client, fy):  # noqa: F811
    client.force_login(fy["board"])
    with mock.patch("core.background._defer"):
        response = _post(client)
        _post(client)  # a reload
        _post(client, press="p2")  # a second press while it builds
    assert response["Location"].endswith("?year=2025#package-run")
    assert not YearEndPackage.objects.exists()  # nothing built inside the request
    run = BackgroundRun.objects.get()
    page = client.get(reverse("financial_statements") + "?year=2025").content.decode()
    assert "data-poll=" in page and "Building the year-end package" in page
    assert 'data-busy="Building…"' not in page  # no second button while it builds
    assert background.execute(run.pk) == "done"
    pkg = YearEndPackage.objects.get()
    run.refresh_from_db()
    assert run.message == f"Package built: {pkg.file_count} files."
    assert run.result_url.endswith(f"?id={pkg.pk}") and run.done == run.total == 5
    page = client.get(reverse("financial_statements") + "?year=2025").content.decode()
    assert "Open the result" in page and 'data-busy="Building…"' in page


def test_a_failed_or_interrupted_build_is_plain(client, fy):  # noqa: F811
    client.force_login(fy["board"])
    with mock.patch("core.background._defer"):
        _post(client)
    run = BackgroundRun.objects.get()
    with mock.patch.object(package, "_invoice_files", side_effect=OSError("store")):
        assert background.execute(run.pk) == "failed"
    run.refresh_from_db()
    assert run.error == background.GENERAL_FAILURE and not YearEndPackage.objects.exists()
    with mock.patch("core.background._defer"):
        _post(client, press="p2")
    again = BackgroundRun.objects.exclude(pk=run.pk).get()
    old = timezone.now() - datetime.timedelta(minutes=background.STALL_MINUTES + 1)
    BackgroundRun.objects.filter(pk=again.pk).update(state="running", updated_at=old)
    background.resume_stalled()
    again.refresh_from_db()
    assert again.state == "failed" and again.error == background.RESTART_FAILURE


def test_only_the_board_and_auditor_build_or_watch(client, fy):  # noqa: F811
    with mock.patch("core.background._defer"):
        run, _ = package.queue_build(2025, actor=fy["board"], token="t")
    client.force_login(fy["manager"])
    assert _post(client, press="m").status_code == 403
    assert client.get(reverse("background_status", args=[run.pk])).status_code == 404
    client.force_login(fy["auditor"])
    assert client.get(reverse("background_status", args=[run.pk])).status_code == 200
    assert BackgroundRun.objects.count() == 1
