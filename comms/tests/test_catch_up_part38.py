"""Catch-up 0.179.6 (#574): statements that may go out in part wait for a letter DocuPost could not
confirm. Fictional data only."""

from __future__ import annotations

from unittest import mock

import pytest

from comms import docupost, print_mail
from comms.models import MailingEvent, ProviderPieceEvent
from comms.tests.test_cr_sweep_part8 import (  # noqa: F401
    _sent_docupost,
    _two_letters,
    books_w,
    d,
    notice,
    postgrid_w,
)
from core.my_items import items_for

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("uncertain", [True, False])
def test_statements_are_mailed_once_an_uncertain_letter_is_looked_up(d, uncertain):  # noqa: F811
    with mock.patch.object(print_mail, "partial_ok", return_value=True):
        mailing = _two_letters(d)
        _sent_docupost(d, mailing)
        odd = next(iter(d["dp"].letters.values()))
        d["dp"].accept_all()
        code = docupost.UNCERTAIN if uncertain else "x"
        odd.update({"status": "failed", "cost": None, "error": {"code": code, "message": "x"}})
        odd.pop("delivery", None)
        print_mail.poll()
        events = MailingEvent.objects.unscoped("t").filter(mailing=mailing)
        piece = ProviderPieceEvent.objects.unscoped("t").get(field="error").piece
        assert print_mail.completes_notice(piece) is uncertain
        [row] = [r for r in print_mail.piece_rows(piece.provider_mailing) if r["failed"]]
        assert row["uncertain"] is uncertain and not row["completes"]
        [item] = [i for i in items_for(d["board"]) if i.title.startswith("Letter to")]
        assert ("look it up" in item.title) is uncertain
        assert ("send it again" in item.title) is not uncertain
        if uncertain:
            assert not events.exists()
            print_mail.mark_checked(piece, actor=d["board"])
        assert events.get().kind == "mailed"


def test_the_only_statement_is_looked_up_never_called_not_sent(d):  # noqa: F811
    """One home's statement, unconfirmed: once looked up the mailing is mailed, so nothing asks
    to print a letter that may have gone."""
    with mock.patch.object(print_mail, "partial_ok", return_value=True):
        mailing = _two_letters(d)
        _sent_docupost(d, mailing)
        for letter in d["dp"].letters.values():
            error = {"code": docupost.UNCERTAIN, "message": "x"}
            letter.update({"status": "failed", "cost": None, "error": error})
            letter.pop("delivery", None)
        print_mail.poll()
        events = MailingEvent.objects.unscoped("t").filter(mailing=mailing)
        for event in ProviderPieceEvent.objects.unscoped("t").filter(field="error"):
            assert not events.exists() and not print_mail.none_sent(mailing)
            print_mail.mark_checked(event.piece, actor=d["board"])
        assert events.get().kind == "mailed"


def test_a_mailing_docupost_refused_is_never_called_mailed_by_looking_one_letter_up(d):  # noqa: F811
    """0.179.6 review: one letter refused, the other unconfirmed, none mailed."""
    with mock.patch.object(print_mail, "partial_ok", return_value=True):
        mailing = _two_letters(d)
        _sent_docupost(d, mailing)
        for n, letter in enumerate(d["dp"].letters.values()):
            error = {"code": docupost.UNCERTAIN if n == 0 else "x", "message": "x"}
            letter.update({"status": "failed", "cost": None, "error": error})
            letter.pop("delivery", None)
        print_mail.poll()
        errors = ProviderPieceEvent.objects.unscoped("t").filter(field="error")
        assert errors.count() > 1
        piece = errors.get(value=docupost.UNCERTAIN).piece
        assert not print_mail.completes_notice(piece) and not print_mail.none_sent(mailing)
        print_mail.mark_checked(piece, actor=d["board"])
        assert not MailingEvent.objects.unscoped("t").filter(mailing=mailing).exists()
        assert print_mail.none_sent(mailing)  # a person prints and marks it


@pytest.mark.parametrize("statements", [True, False])
def test_only_statements_are_said_to_stay_open_for_refused_letters(d, statements):  # noqa: F811
    """0.179.6 rebuilt review, SIR-702: a notice is marked mailed after its last letter."""
    from django.urls import reverse

    from governance.tests.test_live_meeting_090 import _client

    with mock.patch.object(print_mail, "partial_ok", return_value=statements):
        mailing = _two_letters(d)
        _sent_docupost(d, mailing)
        for n, letter in enumerate(d["dp"].letters.values()):
            error = {"code": docupost.UNCERTAIN if n == 0 else "x", "message": "x"}
            letter.update({"status": "failed", "cost": None, "error": error})
            letter.pop("delivery", None)
        print_mail.poll()
        page = _client(d["board"]).get(reverse("paper_mail_detail", args=[mailing.pk]))
    assert page.context["service"]["none_went"] is statements
    words = page.content.decode()
    assert ("stays open for the letters DocuPost refused" in words) is statements
