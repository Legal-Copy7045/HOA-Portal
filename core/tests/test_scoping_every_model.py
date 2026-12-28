"""SEC-002 (D-SEC002): every model that belongs to a home or a person is
scoped, so an unscoped read fails loudly instead of leaking.

A model with a foreign key, one-to-one or many-to-many field to a home
(``community.Lot``), a person (``community.Person``) or an ownership account
(``community.Account``) must have a ``ScopedQuerySet`` default manager and an
owner scope. History tables (django-simple-history) are read only by code that
filters them by the person, in the places listed here."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.apps import apps

from core.scoping import ScopedModel, ScopedQuerySet, UnscopedQueryError

ROOT = Path(__file__).resolve().parents[2]

# Models that point at a home or person only as an audit trail of who did
# something, never as whose record it is, would go here with a reason. None
# today: keep it that way.
NOT_OWNED: dict[str, str] = {
    # The teller is a board-wide setting of an amendment ballot (an owner the
    # board names, shown to every voter as who counts), not owner data; the
    # ballot itself belongs to no home (0.141 release review SEC-001).
    "governance.AmendmentBallot": "teller: the ballot's named independent teller, public to voters",
    # The person the board names to record a plan's rounds (a facilities
    # volunteer) is a board-wide setting of the plan, not that person's own
    # record (release 0.144 review SIR-001).
    "operations.InspectionPlan": "assignee: who the board names to record the plan's rounds",
}

# Production reads of a scoped model's history table, each filtered by the
# person or one object the caller already holds in scope.
HISTORY_READS = {
    # When the seller's end of one home on one day was recorded: only the time leaves.
    # Homes with an owner when a vote opened: a count of homes, never who owned them.
    ("community/owned_homes.py", "rows = Ownership.history.as_of(moment).filter("),
    ("core/policy.py", "made = Ownership.history.filter(id__in=ended, end_date=day)"),
    # This person's own end dates, as recorded before a home's sale was changed.
    ("core/policy.py", "Ownership.history.filter(id__in=[row[0] for rows in own.values()"),
    ("core/policy.py", "Ownership.history.filter(person_id=person.pk"),
    # One home's end dates as recorded at a moment, to answer a date.
    ("community/services.py", "Ownership.history.filter(lot_id=lot_id, history_date__lte=at)"),
    # Who was on the deed when a letter was mailed: ids only (D-REACH).
    ("community/services.py", "for r in Ownership.history.filter("),
    # One home's end dates as they were recorded, read once for a page (HomeDeeds).
    ("community/services.py", "Ownership.history.filter(lot_id=lot_id)"),
    ("documents/models.py", "Ownership.history.filter(person_id=roles.person_id"),
}


def _targets():
    from community.models import Account, Lot, Person

    return {Lot, Person, Account}


def _owned_models():
    targets = _targets()
    for model in apps.get_models():
        if model.__name__.startswith("Historical") or model in targets:
            continue
        fields = [
            f.name
            for f in model._meta.get_fields()
            if f.concrete
            and (f.many_to_one or f.one_to_one or f.many_to_many)
            and f.related_model in targets
        ]
        if fields:
            yield model, fields


def test_every_home_or_person_model_is_scoped():
    missing = [
        f"{model._meta.label} ({', '.join(fields)})"
        for model, fields in _owned_models()
        if model._meta.label not in NOT_OWNED
        and not isinstance(model._default_manager.get_queryset(), ScopedQuerySet)
    ]
    assert missing == [], "not scoped: " + "; ".join(missing)


def test_every_scoped_model_names_whose_rows_an_owner_sees():
    vague = [
        model._meta.label
        for model, _fields in _owned_models()
        if model._meta.label not in NOT_OWNED
        and model.scope_lot_path is None
        and model.scope_person_path is None
        and getattr(model.scope_for_owner, "__func__", None) is ScopedModel.scope_for_owner.__func__
    ]
    assert vague == []


@pytest.mark.django_db
def test_the_sec002_models_refuse_an_unscoped_read():
    from arc.models import ApprovalAcknowledgement, LotNeighbor
    from governance.models import Ballot, BoardVote, MeetingCheckIn
    from operations.models import BoardTask

    for model in (
        ApprovalAcknowledgement,
        LotNeighbor,
        Ballot,
        BoardVote,
        MeetingCheckIn,
        BoardTask,
    ):
        with pytest.raises(UnscopedQueryError):
            list(model.objects.all())
        assert list(model.objects.unscoped("test").none()) == []


@pytest.mark.django_db
def test_an_owner_sees_only_their_own_rows_and_the_board_all():
    import datetime

    from django.utils import timezone

    from community.tests.factories import LotFactory, make_member
    from governance.models import MeetingArrival

    lot_a, lot_b = LotFactory(), LotFactory()
    morgan = make_member(lots=[lot_a])
    casey = make_member(lots=[lot_b])
    board = make_member(board=True, lots=[LotFactory()])
    from governance import services as governance

    meeting = governance.create_meeting(
        title="Board meeting",
        kind="board",
        location="Hillcrest room",
        starts_at=timezone.now() + datetime.timedelta(days=5),
        actor=board,
    )
    for user in (morgan, casey):
        MeetingArrival.objects.create(meeting=meeting, person=user.person, added_by=board)
    mine = MeetingArrival.objects.for_user(morgan)
    assert {a.person_id for a in mine} == {morgan.person.pk}
    assert MeetingArrival.objects.for_user(board).count() == 2


def test_history_tables_are_read_only_where_listed():
    from community import models as community_models

    scoped_history = set()
    for model in apps.get_models():
        history = getattr(model, "history", None)
        if history is not None and isinstance(
            model._default_manager.get_queryset(), ScopedQuerySet
        ):
            scoped_history.add(model.__name__)
    assert "Ownership" in scoped_history and hasattr(community_models, "Ownership")
    pattern = re.compile(r"\b(" + "|".join(sorted(scoped_history)) + r")\.history\.")
    found = set()
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT).as_posix()
        if "/tests/" in rel or "/migrations/" in rel or rel.startswith(("regression/", ".")):
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if pattern.search(line):
                found.add((rel, line.strip()))
    unexpected = {
        (rel, line)
        for rel, line in found
        if not any(rel == f and start in line for f, start in HISTORY_READS)
    }
    assert unexpected == set()
