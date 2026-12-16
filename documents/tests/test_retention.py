"""Records retention (D72): what is due by category and basis, two-person
disposal, legal holds, the stored file removed while every record stays,
the nightly scan, and audit metadata with ids and counts only."""

import datetime

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.tests.test_fresh_registry import _fresh_client
from documents import retention, services
from documents.models import (
    Document,
    DocumentDisposal,
    DocumentVersion,
    RetentionScan,
)
from documents.tests.helpers import pdf

pytestmark = pytest.mark.django_db


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture
def board2():
    return make_member(board=True)


def old_doc(actor, category, title, years_ago, visibility="board", lot=None):
    today = timezone.localdate()
    return services.create_document(
        title=title,
        category=category,
        visibility=visibility,
        lot=lot,
        file=pdf(f"{title}.pdf"),
        dated_on=today.replace(year=today.year - years_ago),
        actor=actor,
    )


def due_titles():
    return {(d.document.title, d.version.number) for d in retention.due()}


def test_financial_records_due_after_seven_years_by_default(board):
    old_doc(board, "financial", "2018 bank statements", 8)
    old_doc(board, "financial", "2024 bank statements", 2)
    old_doc(board, "minutes", "2010 minutes", 16)  # kept forever
    old_doc(board, "governing", "Declaration", 20)  # kept forever
    assert due_titles() == {("2018 bank statements", 1)}


def test_superseded_basis_counts_from_the_replacement(board):
    form = old_doc(board, "forms", "ARC application form", 10)
    assert due_titles() == set()  # the current version is never due by supersession
    services.add_version(form, file=pdf("new.pdf"), actor=board)
    assert due_titles() == set()  # replaced today: 3 years to go


def test_superseded_version_due(board):
    form = old_doc(board, "forms", "Pool pass form", 1)
    services.add_version(form, file=pdf("new.pdf"), actor=board)
    later = timezone.localdate() + datetime.timedelta(days=4 * 366)
    assert {(d.document.title, d.version.number) for d in retention.due(later)} == {
        ("Pool pass form", 1)
    }


def test_rule_change_applies(board):
    old_doc(board, "lot", "2010 survey", 16, lot=LotFactory())
    community.set_rule(key="records.keep_years.lot", value="10", citation="t", actor=SYSTEM)
    assert due_titles() == {("2010 survey", 1)}


def test_minutes_and_governing_documents_are_kept_by_law_whatever_the_setting(board):
    """D109: a board setting cannot make minutes or the governing documents
    disposable (15 Pa.C.S. § 5508; 68 Pa.C.S. § 5205, § 5219)."""
    old_doc(board, "minutes", "2010 minutes", 16)
    gov = old_doc(board, "governing", "Declaration", 20)
    services.add_version(gov, file=pdf("amended.pdf"), actor=board)
    for key in ("records.keep_years.minutes", "records.keep_years.governing"):
        community.set_rule(key=key, value="1", citation="t", actor=SYSTEM)
    later = timezone.localdate() + datetime.timedelta(days=3 * 366)
    assert retention.due(later) == []
    rows = {s["category"]: s for s in retention.schedule()}
    assert rows["minutes"]["permanent"] and rows["minutes"]["years"] == 0


def test_two_person_disposal_removes_the_file_and_keeps_the_records(
    board, board2, django_capture_on_commit_callbacks
):
    doc = old_doc(board, "financial", "2015 ledger", 11)
    version = doc.current_version
    name = version.file.name
    storage = version.file.storage
    assert storage.exists(name)
    [item] = retention.preview()["ready"]
    req = retention.propose([item.version.pk], reason="Schedule, resolution 2027-03", actor=board)
    assert storage.exists(name)  # proposing removes nothing
    assert retention.preview()["ready"] == [] and len(retention.preview()["pending"]) == 1
    with pytest.raises(retention.RetentionError):
        retention.decide(req, approve=True, actor=board)  # not the proposer
    with django_capture_on_commit_callbacks(execute=True):
        assert retention.decide(req, approve=True, note="Checked", actor=board2) == 1
        assert storage.exists(name)  # only once the records are committed
    assert not storage.exists(name)
    # Metadata stays: the version row, the document, a disposal record.
    version = DocumentVersion.objects.get(pk=version.pk)
    assert version.original_filename == "2015 ledger.pdf" and version.sha256
    disposal = DocumentDisposal.objects.get(version=version)
    assert disposal.proposed_by == board and disposal.confirmed_by == board2
    assert disposal.reason == "Schedule, resolution 2027-03" and disposal.years == 7
    doc = Document.objects.unscoped("t").get(pk=doc.pk)
    assert doc.archived  # every version gone: hidden from owners
    assert services.disposed(version) and not services.downloadable(version)
    assert retention.due() == []
    with pytest.raises(AppendOnlyError):
        disposal.delete()
    with pytest.raises(retention.RetentionError):
        retention.decide(req, approve=True, actor=board2)  # decided once
    event = AuditEvent.objects.get(action="records.disposal_confirmed")
    assert event.metadata == {"request_id": req.pk, "disposed": 1, "skipped": 0}


def test_proposer_may_withdraw_and_nothing_is_removed(board):
    doc = old_doc(board, "financial", "2012 ledger", 14)
    req = retention.propose([doc.current_version_id], reason="Schedule", actor=board)
    assert retention.decide(req, approve=False, actor=board) == 0
    assert doc.current_version.file.storage.exists(doc.current_version.file.name)
    assert len(retention.preview()["ready"]) == 1  # can be proposed again


def test_legal_hold_blocks_proposal_and_confirmation(board, board2):
    doc = old_doc(board, "financial", "2016 invoices", 10)
    req = retention.propose([doc.current_version_id], reason="Schedule", actor=board)
    hold = retention.place_hold(category="financial", reason="Claim 2027 (test)", actor=board2)
    assert retention.preview()["held"] and not retention.preview()["ready"]
    assert retention.decide(req, approve=True, actor=board2) == 0  # skipped: held
    assert doc.current_version.file.storage.exists(doc.current_version.file.name)
    assert not DocumentDisposal.objects.exists()
    with pytest.raises(retention.RetentionError):
        retention.propose([doc.current_version_id], reason="Schedule", actor=board)
    retention.release_hold(hold, reason="Claim settled", actor=board)
    with pytest.raises(retention.RetentionError):
        retention.release_hold(hold, reason="again", actor=board)
    req = retention.propose([doc.current_version_id], reason="Schedule", actor=board)
    assert retention.decide(req, approve=True, actor=board2) == 1


def test_document_hold(board, board2):
    doc = old_doc(board, "financial", "2016 audit", 10)
    other = old_doc(board, "financial", "2016 receipts", 10)
    retention.place_hold(document=doc, reason="Audit (test)", actor=board)
    ready = {d.document.pk for d in retention.preview()["ready"]}
    assert ready == {other.pk}
    with pytest.raises(retention.RetentionError):
        retention.place_hold(reason="nothing chosen", actor=board)
    with pytest.raises(retention.RetentionError):
        retention.place_hold(document=doc, reason="", actor=board)


def test_only_the_board_manages_retention(board):
    doc = old_doc(board, "financial", "2016 receipts", 10)
    for user in (
        make_member(roles=[Role.MANAGER]),
        make_member(roles=[Role.AUDITOR]),
        make_member(roles=[Role.SYSADMIN]),
        make_member(lots=[LotFactory()]),
    ):
        with pytest.raises(PermissionDenied):
            retention.propose([doc.current_version_id], reason="x", actor=user)
        with pytest.raises(PermissionDenied):
            retention.place_hold(document=doc, reason="x", actor=user)


def test_nightly_scan_lists_and_tells_the_board_but_removes_nothing(board):
    doc = old_doc(board, "financial", "2014 statements", 12)
    mail.outbox.clear()
    row = retention.scan()
    assert row.due == 1 and isinstance(row, RetentionScan)
    assert len(mail.outbox) == 1 and mail.outbox[0].subject.startswith("[Board]")
    assert "2014 statements" not in mail.outbox[0].body  # titles stay behind sign-in
    assert doc.current_version.file.storage.exists(doc.current_version.file.name)
    retention.scan()
    assert len(mail.outbox) == 1  # no new email while the list did not grow
    event = AuditEvent.objects.filter(action="records.retention_scan").first()
    assert set(event.metadata) == {"due", "held", "removed"}


def test_nightly_scan_removes_a_file_a_disposal_left_behind(board, board2):
    doc = old_doc(board, "financial", "2014 statements", 12)
    version = doc.current_version
    req = retention.propose([version.pk], reason="Schedule", actor=board)
    # Recorded, but the after-commit removal never ran (as if the file store
    # was down at that moment).
    retention.decide(req, approve=True, actor=board2)
    assert version.file.storage.exists(version.file.name)
    row = retention.scan()
    assert row.files_removed == 1 and row.due == 0
    assert not version.file.storage.exists(version.file.name)


def test_disposed_file_is_not_downloadable(client, board, board2):
    doc = old_doc(board, "financial", "2013 statements", 13, visibility="owners")
    req = retention.propose([doc.current_version_id], reason="Schedule", actor=board)
    retention.decide(req, approve=True, actor=board2)
    client.force_login(board)
    response = client.get(reverse("document_download", args=[doc.pk]))
    assert response.status_code == 302
    page = client.get(reverse("document_detail", args=[doc.pk])).content.decode()
    assert "disposed of" in page.lower()
    response = client.get(reverse("document_version_download", args=[doc.pk, 1]))
    assert response.status_code == 302


def test_my_items(board, board2):
    doc = old_doc(board, "financial", "2014 statements", 12)
    assert [i.area for i in retention.my_items(board)] == ["Records retention"]
    retention.propose([doc.current_version_id], reason="Schedule", actor=board)
    assert retention.my_items(board) == []  # own proposal: waiting on someone else
    [item] = retention.my_items(board2)
    assert item.title.startswith("Confirm disposal")
    assert retention.my_items(make_member(roles=[Role.MANAGER])) == []


def test_page_and_views(client, board, board2):
    doc = old_doc(board, "financial", "2014 statements", 12)
    client.force_login(board)
    _fresh_client(client)  # D168: disposing of records asks
    page = client.get(reverse("records_retention")).content.decode()
    assert "2014 statements" in page and "Records retention" in page
    # Missing reason: the page again with the error, nothing proposed.
    response = client.post(
        reverse("records_disposal_propose"), {"version": [doc.current_version_id]}
    )
    assert response.status_code == 200 and "Give a reason" in response.content.decode()
    response = client.post(
        reverse("records_disposal_propose"),
        {"version": [doc.current_version_id], "reason": "Schedule"},
    )
    assert response.status_code == 302
    req = retention.pending_requests().get()
    response = client.post(
        reverse("records_disposal_decide", args=[req.pk]), {"decision": "confirm"}
    )
    assert response.status_code == 200  # refused: own proposal
    assert not DocumentDisposal.objects.exists()
    client.force_login(board2)
    _fresh_client(client)
    response = client.post(
        reverse("records_disposal_decide", args=[req.pk]), {"decision": "confirm"}
    )
    assert response.status_code == 302
    assert DocumentDisposal.objects.count() == 1
    response = client.post(
        reverse("records_hold_place"), {"category": "minutes", "reason": "Dispute (test)"}
    )
    assert response.status_code == 302
    client.force_login(make_member(roles=[Role.MANAGER]))
    assert client.get(reverse("records_retention")).status_code == 403


def test_contract_documents_count_from_the_contract_end(board):
    from documents import renewals
    from operations.models import Contract, ExpenseCategory, Vendor

    today = timezone.localdate()
    c = Contract.objects.create(
        vendor=Vendor.objects.create(name="Snow Co (test)"),
        title="Plowing",
        category=ExpenseCategory.objects.create(code="5200", name="Snow"),
        schedule="annual",
        amount_cap_cents=10_000,
        starts_on=today.replace(year=today.year - 12),
        ends_on=today.replace(year=today.year - 8),
        citation="Minutes",
        state="active",
        entered_by=board,
    )
    renewals.save_contract_terms(c, renewal="manual", file=pdf("plowing.pdf"), actor=board)
    assert {d.document.title for d in retention.due()} == {"Contract: Snow Co (test), Plowing"}
    running = Contract.objects.create(
        vendor=Vendor.objects.create(name="Pond Co (test)"),
        title="Pond care",
        category=ExpenseCategory.objects.get(code="5200"),
        schedule="annual",
        amount_cap_cents=10_000,
        starts_on=today.replace(year=today.year - 12),
        ends_on=today.replace(year=today.year + 1),
        citation="Minutes",
        state="active",
        entered_by=board,
    )
    renewals.save_contract_terms(running, renewal="manual", file=pdf("pond.pdf"), actor=board)
    assert len(retention.due()) == 1  # the running contract's document is not due


@pytest.fixture(autouse=True)
def _at_high_security_level(high_security_level):
    """These tests describe the High security level's rules (D111)."""


def test_confirmed_disposal_keeps_a_certificate_with_the_manifest_hash(
    board, board2, client, django_capture_on_commit_callbacks
):
    """D109: kinds, count, dates, both approvers and a SHA-256 over the
    manifest; append-only; verified on the page; no titles or file names."""
    from documents.models import DisposalCertificate

    a = old_doc(board, "financial", "2014 ledger", 12)
    b = old_doc(board, "financial", "2015 ledger", 11)
    req = retention.propose(
        [a.current_version_id, b.current_version_id], reason="Schedule", actor=board
    )
    with django_capture_on_commit_callbacks(execute=True):
        retention.decide(req, approve=True, actor=board2)
    cert = DisposalCertificate.objects.get(request=req)
    assert cert.files == 2 and cert.by_category == {"financial": 2}
    assert cert.proposed_by == board and cert.confirmed_by == board2
    assert cert.earliest_kept_until < cert.latest_kept_until
    assert len(cert.manifest_sha256) == 64 and retention.verify(cert)
    assert "ledger" not in str(cert.manifest)
    with pytest.raises(AppendOnlyError):
        cert.delete()
    with pytest.raises(AppendOnlyError):
        cert.save()
    tampered = DisposalCertificate(manifest=cert.manifest[:1], manifest_sha256=cert.manifest_sha256)
    assert not retention.verify(tampered)
    client.force_login(board)
    page = client.get(reverse("records_retention")).content.decode()
    assert 'id="certificates"' in page and "Verified" in page
    assert 'id="other-records"' in page and "never disposed of" in page


def test_a_declined_disposal_leaves_no_certificate(board):
    from documents.models import DisposalCertificate

    doc = old_doc(board, "financial", "2013 ledger", 13)
    req = retention.propose([doc.current_version_id], reason="Schedule", actor=board)
    retention.decide(req, approve=False, actor=board)
    assert not DisposalCertificate.objects.exists()


# --- Keep everything forever (D127) ---------------------------------------------------------


def keep_forever(on: bool, actor=SYSTEM):
    community.set_rule(
        key="records.keep_forever", value="true" if on else "false", citation="t", actor=actor
    )


def test_keeping_everything_forever_is_off_by_default_and_changes_nothing(board):
    from community.rules import REGISTRY, rule

    assert rule("records.keep_forever") is False
    assert REGISTRY["records.keep_forever"].bool_labels == (
        "Keep everything forever (no disposal)",
        "Follow the retention schedule",
    )
    old_doc(board, "financial", "2018 bank statements", 8)
    assert due_titles() == {("2018 bank statements", 1)}
    assert not retention.keep_forever()


def test_when_on_nothing_is_due_proposed_or_scanned(board, board2):
    old_doc(board, "financial", "2015 ledger", 11)
    old_doc(board, "forms", "Old form", 1)
    assert len(retention.preview()["ready"]) == 1
    keep_forever(True)
    assert retention.keep_forever()
    assert retention.due() == [] and retention.preview()["ready"] == []
    scan = retention.scan()
    assert (scan.due, scan.held) == (0, 0)
    assert len(mail.outbox) == 0  # nothing to tell the board about
    assert retention.my_items(board) == []
    from documents.tasks import records_retention_scan

    assert records_retention_scan(0) == 0
    # The years stay editable and keep their values while it is on.
    community.set_rule(key="records.keep_years.financial", value="5", citation="t", actor=SYSTEM)
    assert retention.keep_years("financial") == 5
    # Back to the schedule: what is due is due again.
    keep_forever(False)
    assert {t for t, _ in due_titles()} == {"2015 ledger"}


def test_a_proposal_made_earlier_cannot_be_confirmed_while_on(board, board2):
    doc = old_doc(board, "financial", "2012 ledger", 14)
    req = retention.propose([doc.current_version_id], reason="Schedule", actor=board)
    keep_forever(True)
    with pytest.raises(retention.RetentionError, match="kept by the board's choice"):
        retention.decide(req, approve=True, actor=board2)
    assert doc.current_version.file.storage.exists(doc.current_version.file.name)
    # Declining is still possible, and proposing anew is refused.
    assert retention.decide(req, approve=False, actor=board2) == 0
    with pytest.raises(retention.RetentionError, match="kept by the board's choice"):
        retention.propose([doc.current_version_id], reason="Schedule", actor=board)


def test_the_page_says_everything_is_kept_by_the_boards_choice(client, board):
    old_doc(board, "financial", "2015 ledger", 11)
    client.force_login(board)
    page = client.get(reverse("records_retention")).content.decode()
    assert "Propose disposal" in page and 'data-testid="keep-forever"' not in page
    keep_forever(True, actor=board)
    page = client.get(reverse("records_retention")).content.decode()
    assert "Everything is kept, by the board" in page and "Propose disposal" not in page
    assert "Forever (the board&#x27;s choice)" in page or "Forever (the board's choice)" in page
    _fresh_client(client)
    post = client.post(
        reverse("records_disposal_propose"), {"version": [1], "reason": "x"}, follow=True
    )
    assert "kept by the board" in post.content.decode()


def test_the_choice_is_audited_and_shown_in_the_wizard(client, board):
    client.force_login(board)
    page = client.get(reverse("setup_step", args=["records"])).content.decode()
    assert "Keep everything forever (no disposal)" in page
    assert "Follow the retention schedule" in page
    keep_forever(True, actor=board)
    event = AuditEvent.objects.get(action="community.rule_changed")
    assert event.metadata["key"] == "records.keep_forever"
    page = client.get(reverse("community_settings")).content.decode()
    assert "Keep every record forever" in page


def test_a_hold_and_a_disposal_take_the_same_lock(board, board2, monkeypatch):
    """Aikido #35: placing a legal hold and carrying out a disposal are
    serialized, so a hold placed at that moment is never lost."""
    from documents.models import LegalHold

    taken = []
    real = retention.lock

    def spy(model, *keys, **kw):
        taken.append((model, keys))
        return real(model, *keys, **kw)

    monkeypatch.setattr(retention, "lock", spy)
    doc = old_doc(board, "financial", "2014 ledger", 12)
    req = retention.propose([doc.current_version_id], reason="Schedule", actor=board)
    retention.decide(req, approve=True, note="Checked", actor=board2)
    assert (LegalHold, (0,)) in taken
    taken.clear()
    retention.place_hold(category="financial", reason="Claim (test)", actor=board2)
    assert (LegalHold, (0,)) in taken
