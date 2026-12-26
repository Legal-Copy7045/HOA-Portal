"""Catch-up part 22, letters and email (#499, #316): a DocuPost letter that may have been mailed is
looked up first, an answer of the service is kept whole, the record names who mailed a sign-up
letter, a refusal stays in the audit, a stopped run goes on with the next owner, and the public
upload pages read nothing for a browser they would refuse. Fictional data only."""

from __future__ import annotations

from unittest import mock

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import document_send, docupost, papermail, print_mail
from comms.models import MailingEvent, ProviderPieceEvent
from comms.tests.test_cr_sweep_part8 import (  # noqa: F401
    _none_sent,
    _run_of,
    _sent_docupost,
    _two_letters,
    books_w,
    d,
    notice,
    postgrid_w,
)
from core.scoping import system_access

pytestmark = pytest.mark.django_db


# --- DocuPost --------------------------------------------------------------------------------


def _uncertain(d, mailing):  # noqa: F811
    """Every letter failed, and DocuPost can't say whether it went out."""
    _sent_docupost(d, mailing)
    for letter in d["dp"].letters.values():
        letter.update(
            {
                "status": "failed",
                "cost": None,
                "error": {"code": docupost.UNCERTAIN, "message": "x"},
            }
        )
    print_mail.poll()


def test_a_letter_docupost_may_have_mailed_is_looked_up_before_the_mailing_is_closed(d):  # noqa: F811
    with mock.patch.object(print_mail, "partial_ok", return_value=True):
        mailing = _two_letters(d)
        _uncertain(d, mailing)
        pieces = [
            e.piece for e in ProviderPieceEvent.objects.unscoped("t").filter(field="error").all()
        ]
        assert pieces and print_mail.uncertain_letters(mailing)
        assert not print_mail.none_sent(mailing)
        with pytest.raises(papermail.PaperMailError):
            papermail.record_mailed(mailing, actor=d["board"], discard=True)
        for piece in pieces:
            print_mail.mark_checked(piece, actor=d["board"])
    # Looked up, and mailed by hand where DocuPost didn't have it: nobody prints them again (#574).
    assert MailingEvent.objects.unscoped("t").get(mailing=mailing).kind == "mailed"


def test_a_plain_failure_needs_no_look(d):  # noqa: F811
    with mock.patch.object(print_mail, "partial_ok", return_value=True):
        mailing = _two_letters(d)
        _none_sent(d, mailing)
        assert print_mail.none_sent(mailing) and not print_mail.uncertain_letters(mailing)


def test_a_failure_is_kept_with_its_reason_or_not_at_all(d):  # noqa: F811
    mailing = _two_letters(d)
    _sent_docupost(d, mailing)
    for letter in d["dp"].letters.values():
        letter.update({"status": "failed", "cost": None})
    real = print_mail._record

    def stops(piece, field, value, *args, **kwargs):
        if field == ProviderPieceEvent.ERROR:
            raise RuntimeError("the worker stopped here")
        return real(piece, field, value, *args, **kwargs)

    kept = ProviderPieceEvent.objects.unscoped("t").filter(
        field=ProviderPieceEvent.STATUS, value="failed"
    )
    with (
        mock.patch.object(print_mail, "_record", side_effect=stops),
        pytest.raises(RuntimeError),
    ):
        print_mail.poll()
    assert not kept.exists()
    print_mail.poll()
    assert kept.count() == len(d["dp"].letters)


# --- Who mailed it ---------------------------------------------------------------------------


@pytest.mark.parametrize("names", [True, False])
def test_the_sender_is_named_only_where_the_document_keeps_one(names):
    told = []
    doc = mock.Mock(
        names_sender=names,
        people_lots={},
        after_mailed=lambda lots, when, by: told.append(by),
    )
    doc.pin.return_value = doc
    mailing = mock.Mock(
        shared_values={papermail.DOCUMENT: {"kind": "k", "key": "1"}}, groups=[{"lot": 3}]
    )
    now = timezone.now()
    with mock.patch.object(document_send, "load", return_value=doc):
        document_send.mailing_mailed(mailing, now, by=None, sender="Casey")
        document_send.mailing_mailed(mailing, now, by="Morgan", sender="Casey")
    assert told == ["Casey" if names else None, "Morgan"]


# --- The Inbox -------------------------------------------------------------------------------


def test_a_refused_item_about_ones_own_home_stays_in_the_audit(client):
    from comms.tests.test_inbox_ui import _person, mail
    from community.tests.factories import LotFactory, make_member
    from core.models import FeatureSetting
    from operations.models import OwnerRequest

    FeatureSetting.objects.create(key="inbox", enabled=True)
    home = LotFactory(street_address="7 Own Way")
    member = make_member(board=True, lots=[home])
    email = mail(people=[_person(member)])
    client.force_login(member)
    before = AuditEvent.objects.count()
    page = client.post(
        reverse("inbox_new_item", args=[email.pk]),
        {
            "kind": "request",
            "person": _person(member).pk,
            "lot": home.pk,
            "request_type": "general",
            "subject": "x",
            "description": "y",
        },
    )
    assert "This email is about your own home" in page.content.decode().replace("&#x27;", "'")
    new = AuditEvent.objects.order_by("pk")[before:]
    assert [e for e in new if e.actor == member and e.metadata.get("action") == "new_item"]
    assert not OwnerRequest.objects.unscoped("t").exists()


# --- The emails' run -------------------------------------------------------------------------


def test_a_failed_owner_is_counted_as_dealt_with_at_once(notice):  # noqa: F811
    """A restart right after the failure was saved goes on with the next owner."""
    from comms import background_kinds
    from core.models import BackgroundRun

    run = _run_of(notice["comm"])
    BackgroundRun.objects.filter(pk=run.pk).update(done=2)
    run.refresh_from_db()
    background_kinds._keep(run, dealt_with=True, failed=[7])
    kept = BackgroundRun.objects.get(pk=run.pk)
    assert kept.params["failed"] == [7] and kept.done == 3
    background_kinds._keep(run, start_again=True, left=[7], failed=[])
    assert BackgroundRun.objects.get(pk=run.pk).done == 0


# --- The public upload pages (#316 EXP-002) --------------------------------------------------


@pytest.mark.parametrize("name", ["amendment_photo", "vendor_onboarding_upload"])
def test_nothing_is_read_from_a_browser_that_did_not_open_the_link(name):
    with (
        mock.patch("core.uploads.limit_uploads", side_effect=AssertionError("read")),
        system_access("t"),
    ):
        answer = Client().post(reverse(name), {"file": "x"})
    assert answer.status_code == 404


# --- A vote's documents follow its feature (#316 SEC-002) ------------------------------------


@pytest.mark.parametrize("kind", ["vote", "election", "survey"])
def test_the_documents_of_a_vote_close_with_its_feature(kind):
    from core import features

    for name in (f"{kind}_documents", f"{kind}_document_file"):
        assert features.BY_URL[name] == f"{kind}s"


def test_the_ballot_link_says_what_happens():
    from types import SimpleNamespace

    from governance import ballot_links

    target = SimpleNamespace(title="Repave the entrance")
    with (
        mock.patch.object(ballot_links, "_window_text", return_value=""),
        mock.patch("governance.vote_documents.email_lines", return_value=""),
    ):
        _subject, body = ballot_links._email(target, "https://portal.example.test/ballot/x/")
    assert "You will sign in before you vote." in body and "confirm it is you" not in body
