"""CodeRabbit sweep, documents: a changed document that can't be sent leaves the first signing
open; the signed copy may be longer than the limit for sending; an excluded coverage line wins
over the policy's kind; the rescan skips disposed files and goes on after one it can't open;
the renewal email is kept until it goes; a contract renewed by hand is not over; a disposal
and a vote's documents never cross; a comparison is bounded."""

import contextlib
import datetime
from unittest import mock

import pytest
from django.core import mail
from django.utils import timezone

from audit.models import AuditEvent
from community.tests.factories import LotFactory, make_member
from documents import esign, esign_pdf, insurance, renewals, retention, services
from documents import views as doc_views
from documents.models import DocumentDisposal, ScanResult, VersionScan
from documents.tests import (
    test_access_history,
    test_esign,
    test_insurance_fields,
    test_renewals,
    test_retention,
)
from documents.tests.helpers import pdf
from governance.tests.helpers import window_kw

pytestmark = pytest.mark.django_db

board = test_esign.board
signer1 = test_esign.signer1
signer2 = test_esign.signer2
library_doc = test_esign.library_doc
access_world = test_access_history.world
_rules_before_0870 = test_esign._rules_before_0870
_at_high_security_level = test_esign._at_high_security_level


@pytest.fixture
def board2():
    return make_member(board=True)


# --- Signing ------------------------------------------------------------------------------------


def test_the_first_signing_stays_open_when_the_new_version_cannot_be_sent(
    board, signer1, library_doc
):
    envelope = test_esign.send(board, library_doc, [signer1])
    with (
        mock.patch.object(esign, "send", side_effect=esign.EsignError("not now")),
        pytest.raises(esign.EsignError, match="not now"),
    ):
        esign.new_version(envelope, actor=board, file=test_esign.real_pdf(text="Changed"))
    assert esign.state(envelope).status == esign.OPEN
    # Nor does a scan that failed end it; once the file is good, it goes.
    with (
        mock.patch.object(services, "downloadable", return_value=False),
        pytest.raises(esign.EsignError, match="malware scan"),
    ):
        esign.new_version(envelope, actor=board, file=test_esign.real_pdf(text="Changed"))
    assert esign.state(envelope).status == esign.OPEN
    # It stays in the library, as the message says: only there can it be scanned.
    assert library_doc.versions.count() == 2
    new = esign.new_version(envelope, actor=board, file=test_esign.real_pdf(text="Changed"))
    assert new.supersedes_id == envelope.pk
    assert esign.state(envelope).status == esign.CANCELLED


def test_a_changed_file_that_cannot_be_sent_is_not_kept(board, signer1, library_doc):
    envelope = test_esign.send(board, library_doc, [signer1])
    before = library_doc.current_version
    added = []
    real = services.add_version

    def add_version(*args, **kwargs):
        added.append(real(*args, **kwargs))
        return added[-1]

    with (
        mock.patch.object(services, "add_version", side_effect=add_version),
        mock.patch.object(esign, "_sendable", side_effect=esign.EsignError("too long")),
        pytest.raises(esign.EsignError, match="too long"),
    ):
        esign.new_version(envelope, actor=board, file=test_esign.real_pdf(text="Changed"))
    library_doc.refresh_from_db()
    assert library_doc.current_version == before
    assert added and not added[0].file.storage.exists(added[0].file.name)


def test_an_infected_changed_file_is_still_in_the_audit_log(board, signer1, library_doc):
    envelope = test_esign.send(board, library_doc, [signer1])
    changed = test_esign.real_pdf(text="Changed")
    with (
        mock.patch.object(services, "scan", return_value=(ScanResult.INFECTED, "test")),
        pytest.raises(esign.EsignError, match="malware"),
    ):
        esign.new_version(envelope, actor=board, file=changed)
    blocked = AuditEvent.objects.filter(action="document.upload_blocked")
    assert blocked.get().metadata["reason"] == "malware"
    assert library_doc.versions.count() == 1
    assert esign.state(envelope).status == esign.OPEN


def test_an_attachment_refused_by_the_database_leaves_no_file(board):
    from django.core.files.storage import default_storage
    from django.db import transaction

    from documents import attachments

    lot = LotFactory()
    kept = []
    with (
        mock.patch.object(attachments, "record_event", side_effect=RuntimeError("away")),
        mock.patch.object(
            default_storage.__class__,
            "save",
            autospec=True,
            side_effect=_noting(default_storage.__class__.save, kept),
        ),
        pytest.raises(RuntimeError),
        transaction.atomic(),
    ):
        attachments.attach(lot, pdf("plan.pdf"), actor=board)
    assert kept and not any(default_storage.exists(name) for name in kept)


def _noting(save, kept):
    def noted(self, *args, **kwargs):
        kept.append(save(self, *args, **kwargs))
        return kept[-1]

    return noted


def test_a_document_of_the_longest_length_gets_its_signed_copy(
    client, board, signer1, library_doc, monkeypatch
):
    monkeypatch.setattr(esign_pdf.page_count, "__defaults__", (2,))
    envelope = test_esign.send(board, library_doc, [signer1])
    assert envelope.original_pages == 2  # the limit; the certificate comes on top
    test_esign.sign_via_page(client, signer1, envelope)
    assert esign.complete(envelope) is not None
    assert len(test_esign.page_texts(test_esign.signed_bytes(envelope))) > 2
    with pytest.raises(esign_pdf.PdfProblem, match="more than 2 pages"):
        esign_pdf.page_count(test_esign.real_pdf(pages=3).read())


# --- Insurance ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "line", "coverage"),
    [
        ("general_liability", "gl_occurrence", "liability"),
        ("property", "property_blanket", "property"),
    ],
)
def test_an_excluded_line_wins_over_the_policys_kind(board, kind, line, coverage):
    def covers(lines):
        found = mock.Mock(kind=kind)
        rows = [mock.Mock(location="", **x) for x in lines]
        found.coverage_lines.all.return_value = rows
        return insurance._covers(found, coverage)

    excluded = {"kind": line, "limit_cents": None, "limit_text": "Excluded"}
    assert not covers([excluded])
    assert covers([excluded, {"kind": line, "limit_cents": 100, "limit_text": ""}])
    assert covers([])  # its main limit
    assert covers([{"kind": "umbrella", "limit_cents": None, "limit_text": "Excluded"}])


def test_a_liability_policy_that_excludes_it_shows_the_lapse(board):
    fields = test_insurance_fields
    fields._lapsed_gl(board)
    fields._package(
        board,
        kind="general_liability",
        lines=[{"kind": "gl_occurrence", "limit_text": "Excluded"}],
    )
    ended = fields.TODAY - datetime.timedelta(days=1)
    assert ("liability", ended) in insurance.check(fields.TODAY).lapsed


# --- Rescan -------------------------------------------------------------------------------------


def _rescan(actor):
    from io import StringIO

    from django.core.management import call_command

    out = StringIO()
    call_command("rescan_files", actor=actor.email, reason="signatures updated today", stdout=out)
    return out.getvalue()


@pytest.fixture
def sysadmin():
    from community.models import Role

    return make_member(roles=[Role.SYSADMIN])


def _disposed(board, board2, capture, title="2014 statements"):
    doc = test_retention.old_doc(board, "financial", title, 12)
    version = doc.current_version
    req = retention.propose([version.pk], reason="Schedule", actor=board)
    with capture(execute=True):
        retention.decide(req, approve=True, actor=board2)
    return doc, version


def test_the_rescan_leaves_out_disposed_files_and_goes_on_after_a_missing_one(
    board, board2, sysadmin, django_capture_on_commit_callbacks
):
    _doc, gone = _disposed(board, board2, django_capture_on_commit_callbacks)
    lost = test_retention.old_doc(board, "financial", "Lost", 1).current_version
    lost.file.storage.delete(lost.file.name)
    good = test_retention.old_doc(board, "financial", "Good", 1).current_version
    before = {v.pk: v.scans.count() for v in (gone, lost, good)}
    said = _rescan(sysadmin)
    assert "1 file(s) could not be opened" in said
    after = {pk: VersionScan.objects.filter(version_id=pk).count() for pk in before}
    assert after == {
        gone.pk: before[gone.pk],
        lost.pk: before[lost.pk],
        good.pk: 1 + before[good.pk],
    }


def test_the_rescan_goes_on_after_a_file_that_breaks_while_it_is_read(board, sysadmin):
    from documents.management.commands import rescan_files

    bad = test_retention.old_doc(board, "financial", "Bad", 1).current_version
    good = test_retention.old_doc(board, "financial", "Good", 1).current_version
    real, seen = rescan_files.scan, []

    def scan(fh):
        seen.append(fh)
        if len(seen) == 1:
            raise OSError("connection lost")
        return real(fh)

    with mock.patch.object(rescan_files, "scan", side_effect=scan):
        said = _rescan(sysadmin)
    assert "1 file(s) could not be opened" in said and len(seen) >= 2
    assert bad.scans.count() + good.scans.count() >= 1


def test_the_nightly_scan_removes_a_spare_copy_that_would_not_go(
    board, board2, django_capture_on_commit_callbacks
):
    _doc, version = _disposed(board, board2, django_capture_on_commit_callbacks)
    with mock.patch.object(retention, "delete_kept_copy") as spare:
        retention.scan()
    assert mock.call(version.file.name) in spare.call_args_list


def test_the_nightly_scan_deletes_only_while_no_move_of_the_files_finishes(
    board, board2, django_capture_on_commit_callbacks
):
    """Both deletions of a file happen under the one lock a move of the file store takes for
    its last pass (#558)."""
    _doc, version = _disposed(board, board2, django_capture_on_commit_callbacks)
    held, seen = [], []

    @contextlib.contextmanager
    def lock():
        held.append(1)
        yield
        held.pop()

    with (
        mock.patch.object(retention, "uploading", lock),
        mock.patch.object(
            retention, "delete_kept_copy", lambda n: seen.append(("spare", n, bool(held)))
        ),
        mock.patch.object(
            retention, "_remove_file", lambda _s, n: seen.append(("file", n, bool(held)))
        ),
    ):
        retention.scan()
    name = version.file.name
    assert ("spare", name, True) in seen and ("file", name, True) in seen
    assert all(under for _what, _name, under in seen)


# --- Renewals -----------------------------------------------------------------------------------


def test_a_renewal_email_that_failed_is_tried_again(board, django_capture_on_commit_callbacks):
    from comms import board_notice
    from comms.models import BoardNotice

    test_renewals.policy(board, test_renewals.days(1))
    mail.outbox.clear()
    with (
        mock.patch("django.core.mail.send_mail", side_effect=OSError("mail is down")),
        django_capture_on_commit_callbacks(execute=True),
    ):
        assert renewals.send_reminders(test_renewals.TODAY) == 1
    assert mail.outbox == []
    notice = BoardNotice.objects.get()
    assert notice.sent_at is None and notice.due_on == test_renewals.days(1)
    assert renewals.send_reminders(test_renewals.TODAY) == 0  # one reminder, kept by the notice
    assert board_notice.run(notice.pk, now=timezone.now() + datetime.timedelta(days=1))
    assert len(mail.outbox) == 1 and "liability" in mail.outbox[0].body.lower()


def test_a_notice_due_soon_is_never_held_for_a_digest(board):
    from comms import board_notice, notify

    with mock.patch.object(notify, "hold_for_board_digest", return_value=set()) as hold:
        notice = board_notice.record("Renewal due", "x", due=datetime.date(2027, 3, 1))
        board_notice.run(notice.pk, first=True)
    assert hold.call_args.kwargs["due"] == datetime.date(2027, 3, 1)


# --- Retention ----------------------------------------------------------------------------------


def test_a_contract_renewed_by_hand_is_not_over(board):
    today = timezone.localdate()
    ended = today.replace(year=today.year - 8, day=1)
    c = test_renewals.contract(board, ended)
    renewals.save_contract_terms(c, renewal="manual", file=pdf("mowing.pdf"), actor=board)
    assert len(retention.due()) == 1
    renewals.decide_contract(c, decision="renew", note="Renewed by resolution", actor=board)
    assert retention.due() == []


def test_a_contract_the_board_let_end_is_still_over(board):
    today = timezone.localdate()
    c = test_renewals.contract(board, today.replace(year=today.year - 8, day=1))
    renewals.save_contract_terms(c, renewal="manual", file=pdf("mowing.pdf"), actor=board)
    renewals.decide_contract(c, decision="cancel", note="Not renewed", actor=board)
    assert len(retention.due()) == 1


def test_a_file_the_store_refused_to_delete_goes_however_late(
    board, board2, django_capture_on_commit_callbacks
):
    class StoreError(Exception):
        """As botocore's: not an OSError."""

    doc = test_retention.old_doc(board, "financial", "2014 statements", 12)
    version = doc.current_version
    req = retention.propose([version.pk], reason="Schedule", actor=board)
    storage = version.file.storage
    with (
        mock.patch.object(storage, "delete", side_effect=StoreError("down")),
        django_capture_on_commit_callbacks(execute=True),
    ):
        assert retention.decide(req, approve=True, actor=board2) == 1  # no error on the page
        assert retention.scan().files_removed == 0
    assert version.file.storage.exists(version.file.name)
    late = timezone.now() + datetime.timedelta(days=90)
    with mock.patch.object(retention.timezone, "now", return_value=late):
        assert retention.scan().files_removed == 1
    assert not version.file.storage.exists(version.file.name)


def test_a_vote_never_opens_on_a_disposed_document(
    board, board2, django_capture_on_commit_callbacks
):
    from community import services as community
    from governance import services as gov
    from governance import vote_documents as vd
    from governance.models import VoteDocument, VoteDocumentFreeze, VoteStatus

    for key, value in (("vote.quorum_percent", "20"), ("vote.pass_percent", "51")):
        community.set_rule(key=key, value=value, citation="Bylaws (test)", actor=board)
    doc = test_retention.old_doc(board, "financial", "2014 statements", 12, visibility="owners")
    vote = gov.create_vote(
        title="Repave the entrance",
        kind="formal",
        options=["Yes", "No"],
        actor=board,
    )
    vd.add_library(vote, document=doc, actor=board)
    req = retention.propose([doc.current_version.pk], reason="Schedule", actor=board)
    with django_capture_on_commit_callbacks(execute=True):
        retention.decide(req, approve=True, actor=board2)
    assert DocumentDisposal.objects.count() == 1 and VoteDocument.objects.exists()
    with pytest.raises(gov.GovernanceError, match="removed under the records retention"):
        gov.open_vote(vote, actor=board, **window_kw())
    vote.refresh_from_db()
    assert vote.status == VoteStatus.DRAFT and not VoteDocumentFreeze.objects.exists()


def test_opening_a_vote_and_a_disposal_wait_for_each_other(board):
    from core.locks import row_key, table_key
    from documents.models import LegalHold
    from governance import vote_documents as vd

    with (
        mock.patch.object(vd, "frozen", return_value=None),
        mock.patch.object(vd, "_working") as working,
        mock.patch("documents.retention.lock") as lock,
    ):
        working.return_value.select_related.side_effect = lambda *a: (
            [] if lock.called else pytest.fail("read before the lock")
        )
        assert vd.freeze(mock.Mock()) is None
    assert lock.call_args.args == (LegalHold, 0)
    assert table_key(LegalHold) and row_key(0) == 0


# --- Comparing versions -------------------------------------------------------------------------


def test_a_comparison_too_large_to_finish_quickly_is_refused():
    quick = doc_views._quick_to_compare
    assert quick(["a", "b"], ["a", "c"])
    assert not quick(["x"] * 1001, ["x"] * 1000)  # repeated lines: every pair is looked at
    assert not quick([str(n) for n in range(5001)], [])
    assert quick([str(n) for n in range(5000)], [str(n) for n in range(5000)])


def test_a_comparison_within_the_bounds_still_ends_in_time():
    """#558: equal lines among changed ones took close to a minute within the bounds."""
    a = [str(n % 50) for n in range(5000)]
    b = [str(n % 50) if n % 2 else f"new {n}" for n in range(5000)]
    assert doc_views._quick_to_compare(a, b)
    with mock.patch.object(doc_views, "COMPARE_SECONDS", 0.2):
        assert doc_views.side_by_side(a, b) is None
    assert doc_views.side_by_side(["a", "b"], ["a", "c"])[1]["kind"] == "replace"


def test_a_comparison_too_long_is_not_called_unreadable(client, access_world):
    from django.urls import reverse

    client.force_login(access_world["board"])
    url = reverse("document_compare", args=[access_world["public"].pk])
    with (
        mock.patch.object(doc_views, "_text", return_value=["a"]),
        mock.patch.object(doc_views, "_quick_to_compare", return_value=False),
    ):
        said = client.get(url).content.decode()
    assert "too long, or repeat the same lines too often" in said
    with mock.patch.object(doc_views, "_text", return_value=None):
        assert "can't be read" in client.get(url).content.decode().replace("&#x27;", "'")
