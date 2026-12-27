"""Uploading the register again (the documented way to add emails) keeps a collection
stage the board corrected on the Collections page. Fictional data only."""

import datetime

import pytest
from django.utils import timezone

from community import register_import as ri
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from ledger import carried_stage, services
from ledger.models import AccountingSetup, EntryKind

pytestmark = pytest.mark.django_db
OLD = "Old company notice log, October (fictional)"
HEADER = (
    "lot,street_address,owner_name,owner_email,owner_since,ownership_type,"
    "collection_stage,last_notice_on,collection_citation\n"
)


def ago(days):
    return timezone.localdate() - datetime.timedelta(days=days)


@pytest.fixture
def w():
    setup = AccountingSetup.get()
    setup.opening_cash_on, setup.opening_cash_cents = ago(10), 100000
    setup.save()
    board = make_member(board=True)
    lot = LotFactory(number=941, street_address="941 Fictional Lane")
    row = '941,941 Fictional Lane,Pat Imaginary,,2019-06-14,,first,{},"{}"\n'
    first = HEADER + row.format(ago(12).isoformat(), OLD)
    ri.write(ri.check(ri.read_csv(first.encode()), actor=board), actor=board)
    services.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=15000,
        description="Opening balance (test)",
        posted_on=ago(70),
        actor=SYSTEM,
    )
    # The board learns the home is with the attorney and corrects it on Collections.
    carried_stage.record(
        lot,
        stage="attorney",
        last_notice_on=ago(12),
        citation=OLD,
        reason="The old company's lawyer has it",
        actor=board,
    )
    assert carried_stage.with_attorney(lot.pk)
    return board, lot, first


def test_uploading_the_same_file_again_keeps_the_boards_correction(w):
    board, lot, first = w
    ri.write(ri.check(ri.read_csv(first.encode()), actor=board), actor=board)
    assert carried_stage.with_attorney(lot.pk)
    assert carried_stage.in_force(lot.pk).stage == "attorney"


def test_the_check_page_says_that_the_stage_was_kept(w):
    board, _lot, first = w
    result = ri.check(ri.read_csv(first.encode()), actor=board)
    assert any("collection stage was kept" in n.message for n in result.notes)
    assert not result.stages


def test_a_corrected_citation_is_kept_too():
    from types import SimpleNamespace

    file = {"stage": "first", "last_notice_on": ago(12), "citation": OLD}
    rec = SimpleNamespace(
        account_id=None,
        source="page",
        citation="Corrected log",
        **{k: file[k] for k in ("stage", "last_notice_on")},
    )
    assert ri._stage_kept(rec, file, None)
    rec.citation = OLD
    assert not ri._stage_kept(rec, file, None)
