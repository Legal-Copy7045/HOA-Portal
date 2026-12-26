"""D-AI-PAID-KEY-OLDER: the older readers of papers warn first, then wait for a board member to
say the Gemini key is on a paid plan. Fictional data only; nothing is sent."""

from __future__ import annotations

import datetime
import re
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import make_member
from core import ai, credentials, my_items
from core.models import AIPlanWarning, CredentialChange, CredentialValue, FeatureSetting

pytestmark = pytest.mark.django_db

READERS = [
    lambda: ai.read_bank_statement(b"%PDF-"),
    lambda: ai.read_declarations(b"%PDF-", "application/pdf"),
    lambda: ai.read_scanned_pages(b"%PDF-", 1),
    lambda: ai.read_governing_documents([], []),
    lambda: ai.read_signed_form(b"%PDF-", "application/pdf", []),
]


@pytest.fixture
def key(settings, monkeypatch):
    settings.GEMINI_API_KEY = "test-key-not-real"  # nosec B105 - fictional
    monkeypatch.setattr(ai, "_post_with_retries", lambda *a, **kw: pytest.fail("sent"))
    assert ai.api_key()


def _asked(days_ago):
    return AIPlanWarning.objects.create(at=timezone.now() - datetime.timedelta(days=days_ago))


def _stopped():
    for read in READERS:
        with pytest.raises(ai.AIError, match="paid Gemini key"):
            read()
    return True


def test_a_new_portal_sends_no_paper_before_the_answer(key):
    assert ai.papers_stopped() and not ai.papers_warned() and _stopped()


def test_they_go_on_while_the_warning_runs_and_stop_after_it(key):
    from community import docread, scantext
    from ledger.bankfeeds import imports
    from operations import declarations

    ready = (docread.ai_ready, scantext._ai_ready, imports.ai_ready, declarations.ai_ready)
    row = _asked(13)
    assert ai.papers_warned() == timezone.localdate(row.at) + datetime.timedelta(days=14)
    assert all(r() for r in ready) and not ai.papers_stopped()
    assert not ai.private_ready()  # vendors' bills never had a warning time
    later = timezone.now() + datetime.timedelta(days=2)
    with mock.patch("core.ai.timezone.now", return_value=later):
        assert not any(r() for r in ready) and ai.papers_stopped() and _stopped()


def test_the_answer_counts_at_once(key):
    board = make_member(board=True)
    _asked(1)
    ai.say_paid(True, shown=ai.key_mark(), actor=board)
    assert ai.papers_ready() and ai.papers_warned() is None and ai.board_items(board) == []
    ai.say_paid(False, shown=ai.key_mark(), actor=board)  # said to be free: no waiting
    assert ai.papers_stopped() and _stopped() and ai.board_items(board) == []


def test_a_board_that_sees_a_free_plan_stops_them_at_once(client, key):
    board = make_member(board=True)
    _asked(1)
    client.force_login(board)
    page = client.get(reverse("service_costs")).content.decode()
    assert "sc-gemini-free" in page
    client.post(reverse("service_costs"), {"action": "not_paid", "key": ai.key_mark()})
    assert ai.papers_stopped() and _stopped() and ai.board_items(board) == []
    page = client.get(reverse("service_costs")).content.decode()
    assert "sc-gemini-free" not in page and "said this key is on a free plan" in page


@pytest.mark.parametrize(("hours", "reads"), [(-1, True), (1, False)])
def test_a_key_that_took_effect_after_the_warning_began_asks_at_once(monkeypatch, hours, reads):
    """A key saved on Keys and connections, as most are."""
    row = _asked(1)
    monkeypatch.setattr(ai, "_post_with_retries", lambda *a, **kw: pytest.fail("sent"))
    change = CredentialChange.objects.create(
        service="ai", requested_at=row.at + datetime.timedelta(hours=hours)
    )
    CredentialValue.objects.create(
        change=change,
        name="GEMINI_API_KEY",
        ciphertext=credentials.seal("test-key-not-real", "GEMINI_API_KEY", change.pk),
        last4="real",
        key_id=credentials.key_id(),
    )
    credentials.forget()
    assert ai.api_key() == "test-key-not-real" and ai.papers_ready() is reads
    assert len(ai.board_items(make_member(board=True))) == 1


@pytest.mark.parametrize("kind", ["set", "clear"])
def test_a_key_removed_or_replaced_in_the_portal_ends_the_warning(key, kind):
    """What is left in the server's file then was never the key the warning was about."""
    row = _asked(1)
    assert ai.papers_ready()
    CredentialChange.objects.create(
        service="ai", kind=kind, requested_at=row.at + datetime.timedelta(hours=1)
    )
    credentials.forget()
    assert ai.api_key() and ai.papers_stopped() and _stopped()


def test_an_answer_ends_the_warning_for_every_other_key(key, settings):
    _asked(1)
    ai.say_paid(True, shown=ai.key_mark(), actor=make_member(board=True))
    settings.GEMINI_API_KEY = "another-test-key"  # nosec B105 - fictional
    assert ai.papers_stopped() and _stopped()


def test_no_key_says_nothing_about_a_plan(settings):
    settings.GEMINI_API_KEY = ""
    _asked(20)
    assert not ai.papers_ready() and not ai.papers_stopped() and ai.papers_warned() is None
    assert ai.board_items(make_member(board=True)) == []


@pytest.mark.parametrize("days", [1, 20])
def test_the_board_is_told_in_my_items_and_on_the_pages(client, key, days):
    from ledger.bankfeeds import services

    row = _asked(days)
    board, manager = make_member(board=True), make_member(roles=[Role.MANAGER])
    title = "Say whether the Gemini key is on a paid Google plan"
    [item] = [i for i in my_items.items_for(board) if i.title == title]
    assert item.url.endswith("#gemini-plan")
    assert not [i for i in my_items.items_for(manager) if i.title == title]
    FeatureSetting.objects.create(key="bank_feeds", enabled=True)
    services.add_file_account(display_name="Operating", actor=board)
    end = timezone.localdate(row.at) + datetime.timedelta(days=14)
    client.force_login(board)
    for url in ("bank_feed", "service_costs"):
        page = client.get(reverse(url)).content.decode()
        # The whole date: "December 20" is also how "December 2026" begins.
        assert bool(re.search(rf"{end:%B} {end.day}\b", page)) is (days == 1)
        assert "paid Google plan" in page


def test_a_pdf_statement_is_refused_with_the_way_on(key):
    from django.core.files.uploadedfile import SimpleUploadedFile

    from ledger.bankfeeds import imports, services
    from ledger.bankfeeds.base import BankFeedError

    board = make_member(board=True)
    account = services.add_file_account(display_name="Operating", actor=board)
    upload = SimpleUploadedFile("s.pdf", b"%PDF-1.4", content_type="application/pdf")
    with pytest.raises(BankFeedError, match="CSV or Excel"):
        imports.start(account, upload, actor=board)


def test_only_a_portal_already_in_use_is_warned():
    from importlib import import_module

    from django.apps import apps

    begin = import_module("core.migrations.0056_ai_plan_warning").begin_the_warning
    person = make_member(board=True)
    type(person).objects.update(last_login=None)
    begin(apps, None)
    assert not AIPlanWarning.objects.exists()
    type(person).objects.filter(pk=person.pk).update(last_login=timezone.now())
    begin(apps, None)
    assert AIPlanWarning.objects.count() == 1


@pytest.mark.parametrize("answered", [True, False], ids=["confirmed", "warned"])
def test_an_older_reader_sends_with_the_key_that_was_checked(key, monkeypatch, answered):
    """A key replaced between the check and the send is never used for that paper."""
    _asked(1)
    if answered:
        ai.say_paid(True, shown=ai.key_mark(), actor=make_member(board=True))
    sent = []

    def post(model, data, key, timeout):
        sent.append(key)
        raise TimeoutError

    monkeypatch.setattr(ai, "_post_with_retries", post)
    for read in READERS:
        keys = iter(["test-key-not-real"])
        monkeypatch.setattr(ai, "api_key", lambda keys=keys: next(keys, "another-key-not-real"))
        with pytest.raises(ai.AIError):
            read()
    assert sent == ["test-key-not-real"] * len(READERS)
