"""Catch-up 0.179.6 (#590 item 1): a record withheld from a board member as their own matter is
another member's to dispose of, and never stuck. Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import BoardSeat
from community.tests.factories import make_member
from core.scoping import system_access
from documents import retention
from documents.tests.test_retention import old_doc
from governance.models_live import MinutesWithheld

pytestmark = pytest.mark.django_db


@pytest.fixture
def three(high_security_level):  # two board members for a disposal
    return [make_member(board=True) for _ in range(3)]


def _withheld(board, member):
    doc = old_doc(board, "financial", "Alpha dispute papers", 9)
    MinutesWithheld.objects.create(document=doc, member=member)
    return doc


def test_the_member_it_is_about_may_only_decline(client, three):
    first, second, mine = three
    doc = _withheld(first, mine)
    with pytest.raises(retention.RetentionError, match="your own matter"):
        retention.propose([doc.current_version_id], reason="Old", actor=mine)
    client.force_login(mine)
    page = client.get(reverse("records_retention")).content.decode()
    assert f'name="version" value="{doc.current_version_id}"' not in page
    assert retention.my_items(mine) == [] and len(retention.my_items(second)) == 1
    req = retention.propose([doc.current_version_id], reason="Old", actor=first)
    with pytest.raises(retention.RetentionError, match="your own matter"):
        retention.decide(req, approve=True, actor=mine)
    assert AuditEvent.objects.filter(metadata__area="records retention").count() == 2
    page = client.get(reverse("records_retention")).content.decode()
    assert "Confirm disposal" not in page and 'data-testid="own-matter"' in page
    assert ">Decline<" in page
    asked = [i for i in retention.my_items(second) if i.title.startswith("Confirm disposal")]
    assert asked and not [i for i in retention.my_items(mine) if i.title == asked[0].title]
    retention.decide(req, approve=False, actor=mine)
    again = retention.propose([doc.current_version_id], reason="Old", actor=first)
    assert retention.decide(again, approve=True, actor=second) == 1


def test_a_record_is_never_stuck_where_too_few_others_may_act(three):
    first, second, mine = three
    doc = _withheld(first, mine)
    MinutesWithheld.objects.create(document=doc, member=second)
    assert retention.own_matter_ids(mine) == set()  # only one other: two are needed
    req = retention.propose([doc.current_version_id], reason="Old", actor=first)
    assert retention.decide(req, approve=True, actor=mine) == 1


def test_files_nobody_could_confirm_together_are_proposed_apart(three):
    first, second, mine = three
    one, two = _withheld(first, mine), _withheld(first, second)
    both = [one.current_version_id, two.current_version_id]
    with pytest.raises(retention.RetentionError, match="separately"):
        retention.propose(both, reason="Old", actor=first)
    for pk, other in ((both[0], second), (both[1], mine)):
        req = retention.propose([pk], reason="Old", actor=first)
        assert retention.decide(req, approve=True, actor=other) == 1


def test_a_sole_board_member_goes_on_as_before(three):
    first, _second, mine = three
    doc = _withheld(first, mine)
    assert retention.own_matter_ids(mine) == {doc.pk}
    with system_access("t"):
        BoardSeat.objects.exclude(person=mine.person).update(
            ended_on=timezone.localdate() - datetime.timedelta(days=1), end_reason="term_expired"
        )
    assert retention.own_matter_ids(mine) == set()


def test_the_signed_copy_of_a_withheld_record_is_not_theirs_either(three):
    """0.179.6 review, BUG-003."""
    from documents.esign_models import SignatureEnvelope, SignedDocument

    first, _second, mine = three
    doc, signed = _withheld(first, mine), old_doc(first, "financial", "Alpha signed copy", 9)
    envelope = SignatureEnvelope.objects.create(
        ref="S-1",
        title=doc.title,
        document=doc,
        version=doc.current_version,
        original_sha256=doc.current_version.sha256,
        original_pages=1,
        created_by=first,
    )
    SignedDocument.objects.create(
        envelope=envelope,
        document=signed,
        version=signed.current_version,
        sha256=signed.current_version.sha256,
        pages=1,
        sealed=False,
    )
    assert retention.own_matter_ids(mine) == {doc.pk, signed.pk}
    assert retention.own_matter_ids(first) == set()


def test_a_waiting_disposal_stops_once_it_is_the_proposers_own_matter(three):
    """0.179.6 review, SEC-003: at one board member and a notice."""
    from types import SimpleNamespace

    first, second, mine = three
    doc = old_doc(first, "financial", "Alpha dispute papers", 9)
    req = retention.propose([doc.current_version_id], reason="Old", actor=mine)
    MinutesWithheld.objects.create(document=doc, member=mine)
    waiting = SimpleNamespace(target_id=str(req.pk))
    assert "own matter" in retention._apply_delayed(waiting)
    assert retention.decide(req, approve=True, actor=second) == 1
