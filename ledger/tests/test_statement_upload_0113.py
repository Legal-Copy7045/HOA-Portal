"""Upload a statement where it is reconciled (owner 2026-12-15: "On 'reconcile a statement'
wouldn't I need to be able to upload a statement for it to be reconciled?"). Reconcile a
statement and Find the difference offer the Bank feed page's import (D123); it needs no bank
connection and works with the Bank feed feature off; it comes back to Reconcile a statement."""

from __future__ import annotations

import datetime
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.template.loader import render_to_string
from django.urls import reverse

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import features
from ledger.bankfeeds import services
from ledger.bankfeeds.models import StatementImport
from ledger.bankfeeds.views import statement_upload_context

pytestmark = pytest.mark.django_db

DAY = datetime.date(2026, 10, 31)
CSV = "Date,Description,Amount\n2026-10-03,DEPOSIT D0450,450.00\n"


@pytest.fixture
def w():
    board = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    auditor = make_member(roles=[Role.AUDITOR])
    conn = services.add_file_account(display_name="Operating", last_four_digits="0101", actor=board)
    return {"board": board, "manager": manager, "auditor": auditor, "conn": conn}


def test_statement_import_works_with_the_bank_feed_off(client, w):
    assert not features.enabled("bank_feeds")
    client.force_login(w["manager"])
    assert client.get(reverse("bank_feed")).status_code == 404  # the Bank feed page stays off
    response = client.post(
        reverse("bank_import"),
        {
            "account": w["conn"].pk,
            "file": SimpleUploadedFile("october.csv", CSV.encode()),
            "reconcile_date": DAY.isoformat(),
        },
    )
    imp = StatementImport.objects.get()
    review = reverse("bank_import_review", args=[imp.pk])
    assert response["Location"] == review
    page = client.get(review).content.decode()
    assert reverse("bank_feed") not in page.split('class="crumbs"')[1].split("</div>")[0]
    client.post(
        review, {"action": "map", "col_date": "0", "col_description": "1", "col_amount": "2"}
    )
    imp.refresh_from_db()
    back = client.post(
        review, {"action": "commit", "line": list(imp.lines.values_list("pk", flat=True))}
    )
    assert urlsplit(back["Location"]).path == reverse("reconcile")


def test_a_failed_upload_goes_back_to_reconcile(client, w):
    client.force_login(w["manager"])
    response = client.post(
        reverse("bank_import"), {"account": w["conn"].pk, "reconcile_date": DAY.isoformat()}
    )
    assert response["Location"] == reverse("reconcile") + "?date=" + DAY.isoformat()


def test_only_those_who_may_import_get_the_form(w):
    setup = [SimpleNamespace(connection=w["conn"], connection_id=w["conn"].pk)]
    for who in ("board", "manager"):
        ctx = statement_upload_context(w[who], setup, DAY)["statement_upload"]
        assert ctx["accounts"] == [w["conn"]] and ctx["reconcile_date"] == DAY.isoformat()
    assert statement_upload_context(w["auditor"], setup, DAY) == {"statement_upload": None}
    owner = make_member(lots=[LotFactory()])
    assert statement_upload_context(owner, setup, DAY) == {"statement_upload": None}
    assert statement_upload_context(w["board"], [], DAY) == {"statement_upload": None}


def test_the_form_posts_the_import_and_comes_back(w):
    setup = [SimpleNamespace(connection=w["conn"], connection_id=w["conn"].pk)]
    html = render_to_string(
        "ledger/_statement_upload.html", statement_upload_context(w["board"], setup, DAY)
    )
    assert 'data-testid="statement-upload"' in html and "Upload a statement" in html
    assert f'action="{reverse("bank_import")}"' in html
    assert f'name="reconcile_date" value="{DAY.isoformat()}"' in html
    # One account: no choice to make.
    assert f'name="account" value="{w["conn"].pk}"' in html and 'id="su-account"' not in html


def _upload(client, w, **extra):
    return client.post(
        reverse("bank_import"),
        {
            "account": w["conn"].pk,
            "file": SimpleUploadedFile("october.csv", CSV.encode()),
            "reconcile_date": DAY.isoformat(),
            **extra,
        },
    )


def test_an_upload_from_find_the_difference_goes_back_there(client, w):
    """0.113 review BUG-002: with two or more accounts Reconcile lists them, so an upload made
    on one account's Find the difference page comes back to that page, on an error too."""
    client.force_login(w["manager"])
    bench = reverse("books_workbench", args=[7]) + "?period=2026-10"
    failed = client.post(
        reverse("bank_import"),
        {
            "account": w["conn"].pk,
            "reconcile_date": DAY.isoformat(),
            "bench": "7",
            "bench_period": "2026-10",
        },
    )
    assert failed["Location"] == bench
    _upload(client, w, bench="7", bench_period="2026-10")
    imp = StatementImport.objects.get()
    review = reverse("bank_import_review", args=[imp.pk])
    client.post(
        review, {"action": "map", "col_date": "0", "col_description": "1", "col_amount": "2"}
    )
    back = client.post(
        review, {"action": "commit", "line": list(imp.lines.values_list("pk", flat=True))}
    )
    assert back["Location"] == bench


def test_a_forged_return_stays_on_the_portal(client, w):
    client.force_login(w["manager"])
    response = client.post(
        reverse("bank_import"),
        {
            "account": w["conn"].pk,
            "reconcile_date": DAY.isoformat(),
            "bench": "7",
            "bench_period": "//evil.example/x",
        },
    )
    assert response["Location"] == reverse("reconcile") + "?date=" + DAY.isoformat()


def test_discarding_an_upload_from_reconcile_goes_back_there(client, w):
    """0.113 review BUG-005: discard returns where the upload started and forgets it."""
    client.force_login(w["manager"])
    _upload(client, w)
    imp = StatementImport.objects.get()
    back = client.post(reverse("bank_import_review", args=[imp.pk]), {"action": "discard"})
    assert back["Location"] == reverse("reconcile") + "?date=" + DAY.isoformat()
    assert str(imp.pk) not in client.session.get("bank_import_return", {})


def test_the_workbench_form_carries_its_way_back(w):
    setup = [SimpleNamespace(connection=w["conn"], connection_id=w["conn"].pk)]
    ctx = statement_upload_context(w["board"], setup, DAY, bench=(7, "2026-10"))
    html = render_to_string(
        "ledger/_statement_upload.html", {"statement_upload": ctx["statement_upload"]}
    )
    assert '<input type="hidden" name="bench" value="7">' in html
    assert '<input type="hidden" name="bench_period" value="2026-10">' in html
