"""Catch-up part 41: a HEIC or WebP photo is converted before the place it
goes to is locked, so a slow one never holds up anyone else (#635)."""

# ruff: noqa: F811 - pytest fixtures imported by name

import datetime
from types import SimpleNamespace
from unittest import mock

import pytest
from django.db import connection
from django.utils import timezone

from arc import services as arc
from arc.models import ArcState
from arc.tests.test_arc import submitted
from arc.tests.test_arc import w as arc_w  # noqa: F401 - fixture
from community import services as community
from community import vendor_review_photos
from community.models import Account, AccountChangeAction
from community.tests import test_vendor_review_photos as reviews
from community.tests.factories import LotFactory, make_member
from community.tests.test_vendor_review_photos import w as reviews_w  # noqa: F401 - fixture
from core.scoping import system_access
from documents import heic, validation
from documents.attachments import attachments_for
from documents.tests.test_heic_uploads import photo
from operations import inspections
from operations.tests.test_inspections import w as inspections_w  # noqa: F401 - fixture

pytestmark = pytest.mark.django_db


@pytest.fixture
def depth(monkeypatch):
    """How many transactions were open each time a photo was converted."""
    seen = []
    run = heic.subprocess.run

    def spy(*args, **options):
        seen.append(len(connection.savepoint_ids))
        return run(*args, **options)

    monkeypatch.setattr(heic.subprocess, "run", spy)
    return seen


def _post(rf, user):
    request = rf.post("/")
    request.user, request._messages = user, mock.MagicMock()
    return request


def test_an_arc_draft_and_a_permit(arc_w, rf, depth):
    owner = arc_w["owner"]
    req = arc.create_request(lot=arc_w["lot"], title="Deck", description="x", actor=owner)
    add = {"actor": owner, "request": _post(rf, owner)}
    assert arc.add_owner_files(req, [photo()], **add) == 1
    sent = submitted(arc_w)
    with system_access("t"):
        type(sent).objects.filter(pk=sent.pk).update(state=ArcState.APPROVED_PENDING_PERMIT)
    assert arc.add_permit_files(sent, [photo()], **add) == 1
    assert depth == [0, 0]
    assert {a.content_type for a in attachments_for(req)} == {"image/jpeg"}


def test_a_vendor_review(reviews_w, depth):
    review = reviews._review(reviews_w)
    vendor_review_photos.add_photo(
        actor=reviews_w["owner_a"], review=review, uploaded=photo(), caption=""
    )
    assert depth == [0]


def test_an_inspection(inspections_w, depth):
    board = inspections_w["board"]
    inspection = inspections.start_inspection(inspections_w["plan"], actor=board)
    inspections.add_photo(inspection, actor=board, uploaded=photo())
    inspections.add_report(inspection, actor=board, uploaded=photo())
    assert depth == [0, 0]


def test_an_opening_balance(depth):
    from core.policy import SYSTEM
    from ledger.books import funds, opening
    from ledger.books.models import Fund
    from ledger.models import BankConnection

    board = make_member(board=True)
    bank = BankConnection.objects.create(provider="file", display_name="A", created_by=board)
    funds.save_account(
        bank, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=None, actor=SYSTEM
    )
    start = datetime.date(2026, 3, 31)
    opening.record(bank, as_of=start, balance_cents=100, evidence=photo(), actor=board)
    assert depth == [0]


def test_a_deed(depth):
    lot = LotFactory()
    owner = make_member(lots=[lot])
    with system_access("t"):
        account = Account.objects.get(lot=lot)
    community.request_account_change(
        account,
        action=AccountChangeAction.ADD_OWNER,
        name="Casey Morgan",
        email="casey@example.com",
        ownership_type="joint",
        deed_date=timezone.localdate(),
        deed=photo("deed.heic"),
        actor=owner,
    )
    assert depth == [0]


def test_a_recorded_amendment(depth, monkeypatch):
    from governance import amendment_paper, amendment_record

    def locked(ballot_id):
        raise RuntimeError("locked")

    monkeypatch.setattr(amendment_paper, "_hold_ballot", locked)
    upload = photo()
    with pytest.raises(RuntimeError, match="locked"):
        amendment_record.record_recorded(
            SimpleNamespace(pk=1),
            on=timezone.localdate(),
            instrument="2026-1",
            uploaded=upload,
            actor=make_member(board=True),
        )
    assert depth == [0]
    assert validation.take_upload(upload)[1].ext == "jpg" and depth == [0]  # not made twice


def test_a_refused_photo_is_refused_once_with_its_reason(depth):
    upload = photo(data=b"\x00\x00\x00\x18ftypheic" + bytes(40))
    validation.convert_ahead(upload, None)
    with pytest.raises(validation.UploadRejected, match="could not be read"):
        validation.take_upload(upload)
    assert depth == [0]


def test_an_owners_topic_for_a_meeting(depth):
    """SIR-4804."""
    from governance import agenda

    lot = LotFactory()
    agenda.request_topic(lot=lot, title="Lights", file=photo(), actor=make_member(lots=[lot]))
    assert depth == [0]
