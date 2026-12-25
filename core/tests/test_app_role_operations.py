"""The operations that used to lock append-only rows, run end to end as the
runtime database role (0.51.0 production bug).

The rest of the suite runs as the owner role, which holds every privilege, so
a ``SELECT ... FOR UPDATE`` on an append-only table (refused to the runtime
role: UPDATE is revoked there) never failed in a test. Here Django's own
connection logs in as ``DB_APP_ROLE`` for the operation itself, as web and
worker do on the server. The data is set up as the owner role first and
committed, so these tests commit and flush (as the concurrency tests do).
"""

from __future__ import annotations

import datetime
import os
from contextlib import contextmanager

import pytest
from django.db import connection, transaction
from django.utils import timezone

from community.models import Person, Role
from community.tests.factories import LotFactory, make_member
from core.locks import lock, row_key, table_key
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)
TODAY = timezone.localdate()


@pytest.fixture(scope="module", autouse=True)
def _allow_flush(django_db_setup, django_db_blocker):
    """Committed tests are flushed with TRUNCATE, which the append-only
    triggers refuse: switch them off for this module only, as the concurrency
    tests do. The runtime role's grants, which refuse the row locks, stay."""
    with django_db_blocker.unblock(), connection.cursor() as cursor:
        cursor.execute(
            "SELECT DISTINCT c.relname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE NOT t.tgisinternal AND n.nspname = current_schema()"
        )
        tables = [row[0] for row in cursor.fetchall()]
        for table in tables:
            cursor.execute(f'ALTER TABLE "{table}" DISABLE TRIGGER USER')  # nosec B608
    yield
    with django_db_blocker.unblock(), connection.cursor() as cursor:
        for table in tables:
            cursor.execute(f'ALTER TABLE "{table}" ENABLE TRIGGER USER')  # nosec B608


@contextmanager
def as_app_role():
    """Django's default connection logs in as the runtime role for the block."""
    from django.conf import settings

    role = settings.DB_APP_ROLE
    assert role, "tests must run with DB_APP_ROLE set"
    saved = {k: connection.settings_dict[k] for k in ("USER", "PASSWORD")}
    connection.close()
    connection.settings_dict["USER"] = role
    connection.settings_dict["PASSWORD"] = os.environ.get("DB_APP_PASSWORD_FOR_TESTS", "hoa_app")
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_user")
            assert cursor.fetchone()[0] == role
        yield
    finally:
        connection.close()
        connection.settings_dict.update(saved)


def test_the_app_role_really_is_refused_a_row_lock():
    """The harness works: as the runtime role, a row lock on an append-only
    table fails, as it did on the live server."""
    from django.db.utils import ProgrammingError

    from ledger.models import LedgerEntry

    with as_app_role(), pytest.raises(ProgrammingError), transaction.atomic(), system_access("t"):
        list(LedgerEntry.objects.select_for_update().filter(pk=0))


def test_recording_a_refund_as_the_app_role():
    from ledger import services as ledger
    from ledger.models import EntryKind, LedgerEntry

    board = make_member(board=True)
    lot = LotFactory(street_address="1 Alpha Way")
    make_member(lots=[lot])
    payment = ledger.record_payment(
        lot=lot,
        amount_cents=5000,
        received_on=TODAY,
        method="check",  # online ones come only from the Stripe sync
        reference="ch_qa_000001",
        actor=SYSTEM,
    )
    with as_app_role():
        refund = ledger.record_online_refund(
            payment=payment, amount_cents=1200, refund_id="re_qa_000001", actor=board
        )
        assert refund.kind == EntryKind.REFUND
        with pytest.raises(ledger.LedgerError):  # the same refund twice
            ledger.record_online_refund(
                payment=payment, amount_cents=1200, refund_id="re_qa_000001", actor=board
            )
    with system_access("t"):
        assert LedgerEntry.objects.filter(kind=EntryKind.REFUND).count() == 1


def test_bank_signers_added_and_removed_as_the_app_role():
    """0.55.0: the register serialises with core.locks.lock (append-only)."""
    from ledger import signers
    from ledger.models import BankConnection
    from ledger.models_controls import BankSignerEvent

    board = make_member(board=True)
    board2 = make_member(board=True)
    conn = BankConnection.objects.create(provider="file", display_name="Ops", created_by=board)
    with system_access("t"):
        pid = Person.objects.get(user=board2).pk
    with as_app_role():
        signers.add(conn, person_id=pid, on=TODAY, resolution_ref="R-1", actor=board)
        signers.remove(conn, person_id=pid, on=TODAY, resolution_ref="R-2", actor=board)
    assert BankSignerEvent.objects.unscoped("test").count() == 2


def test_closing_a_month_and_reopening_it_as_the_app_role():
    from ledger.books import periods
    from ledger.books.models import CloseHow, PeriodKind, PeriodReopenDecision

    board = make_member(board=True)
    board2 = make_member(board=True)
    last_month = (TODAY.replace(day=1) - datetime.timedelta(days=1)).strftime("%Y-%m")
    with as_app_role():
        close = periods.close_period(
            kind=PeriodKind.MONTH, key=last_month, summary={}, how=CloseHow.MANUAL, actor=board
        )
        req = periods.request_reopen(close, reason="A check was missed", actor=board)
        with pytest.raises(periods.PeriodError):
            periods.request_reopen(close, reason="A check was missed again", actor=board2)
        periods.decide_reopen(req, approve=True, actor=board2)
        with pytest.raises(periods.PeriodError):
            periods.decide_reopen(req, approve=True, actor=board2)
    assert PeriodReopenDecision.objects.filter(request=req, approved=True).count() == 1


def test_a_journal_entry_and_a_charge_back_approved_and_reversed_as_the_app_role():
    """0.54.0: the decisions take an advisory lock on the append-only
    proposal, never a row lock."""
    from ledger import chargebacks
    from ledger.books import adjustments, funds
    from ledger.models import AccountingSetup

    board = make_member(board=True)
    board2 = make_member(board=True)
    lot = LotFactory(street_address="1 Alpha Way")
    make_member(lots=[lot])
    funds.ensure_default_categories()
    setup = AccountingSetup.get()
    setup.opening_cash_on = TODAY - datetime.timedelta(days=40)
    setup.save()
    with as_app_role():
        entry = adjustments.enter(
            entry_on=TODAY,
            reason="Prepaid insurance",
            lines=[
                adjustments.LineInput(funds.PREPAID_ACCOUNT, "operating", 1000),
                adjustments.LineInput("6950 Adjustments", "operating", 0, 1000),
            ],
            actor=board,
        )
        adjustments.approve(entry, actor=board2)
        rev = adjustments.reverse(entry, entry_on=TODAY, reason="Error", actor=board)
        adjustments.approve(rev, actor=board2)
        cb = chargebacks.propose(
            lot=lot,
            amount_cents=2500,
            description="Returned check fee",
            citation_kind="policy",
            citation="Collection policy 2024-3",
            actor=board,
        )
        chargebacks.approve(cb, actor=board2)
        chargebacks.reverse(cb, reason="Waived", actor=board2)
    assert adjustments.status(rev) == "approved"


def test_an_investment_approved_rolled_over_and_reversed_as_the_app_role():
    """Investments (0.54.0): the decision, the events and a reversal take
    advisory locks only (append-only rows)."""
    from ledger import investments as inv
    from ledger.books import funds
    from ledger.models_investments import InvestmentEvent

    funds.ensure_default_categories()
    board = make_member(board=True)
    board2 = make_member(board=True)
    holding = inv.record_purchase(
        kind="cd",
        institution="Example Bank",
        last_four="1234",
        fund="reserve",
        purchased_on=TODAY - datetime.timedelta(days=10),
        principal_cents=1_000_000,
        rate_bp=400,
        matures_on=TODAY + datetime.timedelta(days=100),
        interest_paid="maturity",
        actor=board,
    )
    with as_app_role():
        inv.decide_purchase(holding, approve=True, actor=board2)
        interest = inv.record_interest(holding, on=TODAY, cents=500, reinvested=True, actor=board)
        inv.reverse_event(interest, reason="Typed twice", actor=board)
        new = inv.record_rollover(
            holding,
            on=TODAY,
            interest_cents=100,
            rate_bp=410,
            matures_on=TODAY + datetime.timedelta(days=200),
            actor=board,
        )
    assert inv.principal_now(new) == 1_000_100
    assert InvestmentEvent.objects.filter(reverses__isnull=False).count() == 1


def test_a_reimbursement_claim_submitted_and_approved_as_the_app_role():
    from documents.tests.helpers import pdf
    from governance import services as governance
    from operations import reimbursements as rb
    from operations.models import ExpenseCategory, ReimbursementDecision

    category = ExpenseCategory.objects.create(code="5400", name="Supplies")
    board = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    board2 = make_member(board=True)
    make_member(roles=[Role.MANAGER])
    member = make_member(lots=[LotFactory(street_address="2 Alpha Way")])
    committee = governance.create_committee(name="Grounds", actor=board)
    with system_access("t"):
        person = Person.objects.get(user=member)
    governance.appoint_committee_member(committee, person=person, actor=board)
    with as_app_role():
        claim = rb.submit(
            amount_cents=4250,
            spent_on=TODAY - datetime.timedelta(days=3),
            payee="Hardware store",
            category=category,
            description="Paint for the pavilion",
            files=[pdf("receipt.pdf")],
            actor=member,
        )
        rb.approve(claim, actor=board2)
        assert rb.state(claim)["status"] == "approved"
        with pytest.raises(rb.ReimbursementError):
            rb.approve(claim, actor=board)
    with system_access("t"):
        assert ReimbursementDecision.objects.filter(claim_id=claim.pk).count() == 1


def test_the_historic_import_and_a_correction_as_the_app_role():
    from ledger.historic import services
    from ledger.historic.models import HistoricBatch, HistoricCorrection, HistoricRecord
    from ledger.tests import historic_helpers as h
    from operations.models import ExpenseCategory

    ExpenseCategory.objects.get_or_create(code="5100", defaults={"name": "Lawn care"})
    board = make_member(board=True)
    board2 = make_member(board=True)
    tables = h.quarter()
    first = h.upload(tables, "2026-07", "2026-09", board)
    h.map_all(first, board)
    with as_app_role():
        services.commit(first, expect=services.preview(first).fingerprint(), actor=board)
        with pytest.raises(services.HistoricError):
            services.commit(first, expect=services.preview(first).fingerprint(), actor=board)
    assert HistoricBatch.objects.count() == 1
    changed = h.quarter(lawn="1100.00")
    second = h.upload(changed, "2026-07", "2026-09", board)
    view = services.preview(second)
    with as_app_role():
        services.commit(second, expect=view.fingerprint(), actor=board)
        correction = HistoricCorrection.objects.order_by("id").first()
        assert correction is not None
        services.decide(correction, accept=True, reason="Report reissued", actor=board2)
    assert HistoricRecord.objects.filter(row_id=correction.row_id).count() == 2


def test_signing_an_envelope_to_completion_as_the_app_role(high_security_level):
    """E-signature signing, seen failing live: ``_locked`` row-locked the
    append-only envelope. Two signers sign (each once only) and the envelope
    completes into the signed copy, all as the runtime role."""
    from documents import esign
    from documents import services as documents
    from documents.models import EventKind, SignatureEnvelope, SignatureEvent, SignedDocument
    from documents.tests.test_esign import name_of, person_of, real_pdf

    board = make_member(board=True)
    signer1 = make_member(board=True)
    signer2 = make_member(board=True)
    doc = documents.create_document(
        title="Code of conduct",
        category="policies",
        visibility="board",
        file=real_pdf(),
        actor=board,
    )
    envelope = esign.send(
        actor=board,
        title="Code of conduct 2027",
        kind="conduct",
        lines=[("person", person_of(u).pk) for u in (signer1, signer2)],
        document=doc,
    )
    with as_app_role():
        for user in (signer1, signer2):
            slot = envelope.slots.unscoped("test").get(user=user, replaced_by__isnull=True)
            esign.sign(
                slot,
                actor=user,
                typed_name=name_of(user),
                consent=True,
                factor="totp",
                fingerprint=envelope.original_sha256,
            )
            with pytest.raises(esign.EsignError):  # once only
                esign.sign(
                    slot,
                    actor=user,
                    typed_name=name_of(user),
                    consent=True,
                    factor="totp",
                    fingerprint=envelope.original_sha256,
                )
        esign.complete(envelope)
    assert SignatureEvent.objects.filter(envelope=envelope, kind=EventKind.SIGNED).count() == 2
    assert SignedDocument.objects.filter(envelope=envelope).count() == 1
    assert SignatureEnvelope.objects.filter(supersedes=envelope).count() == 0


def test_lock_serialises_like_a_row_lock_and_ends_at_commit(app_role_connection):
    """The same row gives the same lock, another row does not; commit frees it."""
    from ledger.models import LedgerEntry

    def try_lock(key):
        with app_role_connection.transaction():
            return app_role_connection.execute(
                "SELECT pg_try_advisory_xact_lock(%s, %s)",
                [table_key(LedgerEntry), row_key(key)],
            ).fetchone()[0]

    with transaction.atomic():
        lock(LedgerEntry, 41)
        assert try_lock(41) is False
        assert try_lock(42) is True
    assert try_lock(41) is True
    with pytest.raises(RuntimeError):
        lock(LedgerEntry, 41)  # outside a transaction it would end at once


def test_a_scanned_document_queued_and_read_as_the_app_role():
    """Queueing locks the scan without a row lock on its append-only version, and
    the reading stores as the runtime role (0.153.0 stand-in SIR-101)."""
    from unittest import mock

    from community import scantext
    from community.models import ScanLine, ScanReading
    from community.tests import test_scantext as t

    board = make_member(board=True, lots=[LotFactory(street_address="3 Gamma Way")])
    document = t._upload(board)
    ScanReading.objects.filter(document=document).delete()
    with as_app_role():
        with mock.patch("community.tasks.read_scanned_document.defer"):
            reading = scantext.queue(document, again=True)
        assert reading is not None
        with (
            mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"),
            mock.patch("core.ai.paid_key", return_value=True),
        ):
            scantext.run(reading.pk, ocr=t._ocr(), reader=t._reader(), image=lambda d, n: b"png")
        reading.refresh_from_db()
    assert reading.state == ScanReading.State.DONE
    assert reading.readers == ScanReading.Readers.BOTH  # both read it, so lines were compared
    assert ScanLine.objects.filter(page__reading=reading).exists()
