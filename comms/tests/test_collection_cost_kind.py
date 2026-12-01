"""A collection notice's mailing cost is a collection cost on the owner's
account (owner 2026-11-30), not an "other charge": it shows as one, totals
with collection costs in the books, and only the board takes it back (D146)."""

import pytest

from comms.tests.test_print_mail import (
    CITE,
    _case_copy,
    _rule,
    w,  # noqa: F401 - the shared fixture
)
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access
from ledger import collection_costs, services
from ledger.models import EntryKind

pytestmark = pytest.mark.django_db


def test_by_hand_postage_is_a_collection_cost_with_its_rule(w):  # noqa: F811
    _rule(w)
    _case, letter, _mailing = _case_copy(w)
    row = collection_costs.charge(letter, 73, how="by_hand", actor=w["board"])
    entry = row.entry
    assert entry.kind == EntryKind.LEGAL_COST
    assert entry.description.startswith("Collection cost: mailing of first delinquency notice")
    assert CITE in entry.description
    with system_access("t"):
        statement = services.owner_statement(w["lot_a"].pk, None)
    assert any(e.pk == entry.pk for e in statement.entries)


def test_only_the_board_takes_a_mailing_collection_cost_back(w):  # noqa: F811
    _rule(w)
    _case, letter, _mailing = _case_copy(w)
    entry = collection_costs.charge(letter, 73, how="by_hand", actor=w["manager"]).entry
    from django.core.exceptions import PermissionDenied

    with pytest.raises(PermissionDenied):  # the manager never decides
        services.reverse_entry(entry, reason="Sent twice", actor=w["manager"])
    reversal = services.reverse_entry(entry, reason="Sent twice", actor=w["board"])
    assert reversal.amount_cents == -73


def test_a_collection_cost_needs_its_citation_on_the_direct_path(w):  # noqa: F811
    with pytest.raises(services.LedgerError):
        services.post_charge(
            lot=w["lot_a"],
            kind=EntryKind.LEGAL_COST,
            amount_cents=73,
            description="Collection cost",
            actor=w["board"],
        )


def test_never_on_the_board_members_own_home(w):  # noqa: F811
    _rule(w)
    own = LotFactory()
    member = make_member(board=True, lots=[own])
    _case, letter, _mailing = _case_copy(w, lot=own)
    with pytest.raises(collection_costs.MailingCostError):
        collection_costs.charge(letter, 73, how="by_hand", actor=member)
