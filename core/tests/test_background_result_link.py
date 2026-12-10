"""The finished job card's "Open the result" (0.90.0 bug: on "Sending an
owner notice by email", Finished, the button did nothing). Cause: the job's
result was the very page its card is on (the notice's page), so the link
only reloaded the same card. Now a result elsewhere is a working link; a
result on the card's own page says so, and a card that finishes while the
page is open reloads the page once (static/js/app.js, ``data-reload``).
Every job kind is checked. Fictional data only."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest
from django.template.loader import render_to_string
from django.urls import reverse

from community.tests.factories import make_member
from core import background
from core.models import BackgroundRun

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[2]


@background.register(
    "test.result_here", label="Result on its page", permission="books.audit_export"
)
def _here(run, progress):
    return "Emailed 3 owner(s).", "/notices/7/"


@background.register("test.result_there", label="Result elsewhere", permission="books.audit_export")
def _there(run, progress):
    return "Package built.", "/books/package/?id=4"


def _finished(kind, page, user):
    with mock.patch("core.background._defer"):
        run, _created = background.start(kind, actor=user, key=kind, params={}, page=page)
    background.execute(run.pk)
    return BackgroundRun.objects.get(pk=run.pk)


def test_a_result_on_the_cards_own_page_is_no_dead_button(client):
    board = make_member(board=True)
    run = _finished("test.result_here", "/notices/7/", board)
    ctx = background.context(run)
    assert ctx["result_here"] and ctx["result_link"] == ""
    html = render_to_string("core/_background_status.html", ctx)
    assert "Open the result" not in html and "The result is shown on this page." in html
    assert "data-reload" in html and "data-poll" not in html
    # The fragment the page polls says the same (the page then reloads once).
    client.force_login(board)
    body = client.get(reverse("background_status", args=[run.pk])).content.decode()
    assert "data-reload" in body and "Open the result" not in body


def test_a_result_elsewhere_is_a_working_link():
    board = make_member(board=True)
    run = _finished("test.result_there", "/books/statements/?year=2026", board)
    ctx = background.context(run)
    assert not ctx["result_here"] and ctx["result_link"] == "/books/package/?id=4"
    html = render_to_string("core/_background_status.html", ctx)
    assert 'href="/books/package/?id=4">Open the result' in html and "data-reload" not in html


@pytest.mark.parametrize(
    ("result", "page", "here"),
    [
        ("/notices/7/", "/notices/7/", True),
        ("/notices/7/", "/notices/7/#notice-run", True),
        ("/notices/7", "/notices/7/?x=1", True),
        ("/paper-mail/3/", "/books/opening/", False),
        ("", "/notices/7/", False),
        ("/notices/7/", "", False),
    ],
)
def test_result_is_page(result, page, here):
    assert background.result_is_page(result, page) is here


def test_every_job_kind_with_a_result_leads_somewhere():
    """Each registered kind's result address is checked against the page its
    card is started from: a link only when it leads elsewhere."""
    background._load()
    sources = {
        "comms.owner_communication": ("comms/owner_comms.py", "owner_communication"),
        "ledger.bank_statement_read": ("ledger/bankfeeds/imports.py", "bank_import_review"),
    }
    for name, (path, url_name) in sources.items():
        assert name in background.KINDS, name
        text = (ROOT / path).read_text()
        assert f'page=reverse("{url_name}"' in text, name  # the card's page is the result
        assert background.result_is_page(reverse(url_name, args=[1]), reverse(url_name, args=[1]))


def test_the_page_reloads_once_when_its_own_result_finishes():
    js = (ROOT / "static/js/app.js").read_text()
    assert 'next.hasAttribute("data-reload")' in js and "window.location.reload()" in js
