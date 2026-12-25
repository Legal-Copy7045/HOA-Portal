"""The resale certificate states what is on file about the home (rest review
2026-12-25, issue 707): item 10 never prints "None" while a violation record
that was neither withdrawn nor marked fixed exists, the person issuing sees
those records first, and item 9 lists every policy in force."""

import datetime
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from compliance import services as compliance
from core.workflow import WorkflowError
from documents.renewal_models import InsurancePolicy, PolicyKind
from ledger import resale, services
from ledger.tests import test_resale_issue as base

pytestmark = pytest.mark.django_db
w = base.w
ready = base.ready
no_network = base.no_network

TODAY = timezone.localdate()
UNAPPROVED = "Unapproved architectural change"


def _item10(obj) -> str:
    text = base._text(services.resale_certificate(obj))
    return re.search(r" 10\. (.*?) 11\. ", text).group(1)


def _report(ready, category="unapproved"):
    return compliance.report(
        lot=ready["lot"],
        category=category,
        description="Shed built without an approved request (test).",
        actor=ready["board"],
    )


def _upheld(ready):
    v = _report(ready)
    for action, note in (
        ("send_notice", ""),
        ("schedule_hearing", "January 5, 7 PM (test)"),
        ("uphold", "Upheld: remove the shed (test)"),
    ):
        v = compliance.VIOLATION.apply(v, action, actor=ready["board"], note=note)
    return v


def test_item_10_states_a_reported_alteration_before_its_notice(ready, no_network):
    """The board recorded it, so it knows: the certificate says so in neutral
    words, issued or as a draft, and never "None"."""
    _report(ready)
    item = _item10(ready["obj"])
    assert f"{UNAPPROVED} (reported on " in item
    assert "under review, no notice sent" in item
    base._issue(ready["obj"], ready["treasurer"])
    issued = base._text(base._stored(ready["obj"])).split("10. The Executive Board")[1][:500]
    assert "unless otherwise stated here: None" not in issued
    assert UNAPPROVED in issued


def test_item_10_keeps_an_upheld_alteration_after_its_record_is_closed(ready):
    """Close files the record; it does not say the shed is gone."""
    v = _upheld(ready)
    assert f"{UNAPPROVED} (notice of " in _item10(ready["obj"])
    compliance.VIOLATION.apply(v, "close", actor=ready["board"])
    item = _item10(ready["obj"])
    assert UNAPPROVED in item
    assert "upheld by the Executive Board on" in item
    assert "record closed on" in item


@pytest.mark.parametrize("end", ["dismiss", "mark_cured", "cured_then_closed"])
def test_a_withdrawn_or_fixed_record_is_not_stated(ready, end):
    v = _report(ready)
    if end == "dismiss":
        compliance.VIOLATION.apply(v, "dismiss", actor=ready["board"], note="Not a violation.")
    else:
        v = compliance.VIOLATION.apply(v, "send_notice", actor=ready["board"])
        v = compliance.VIOLATION.apply(v, "mark_cured", actor=ready["board"])
        if end == "cured_then_closed":
            compliance.VIOLATION.apply(v, "close", actor=ready["board"])
    assert resale.violations_on_file(ready["lot"]) == []
    assert "unless otherwise stated here: None" in "10. " + _item10(ready["obj"])


def test_another_homes_record_is_never_stated(ready):
    from community.tests.factories import LotFactory

    compliance.report(
        lot=LotFactory(),
        category="unapproved",
        description="Fence at another home (test).",
        actor=ready["board"],
    )
    assert resale.violations_on_file(ready["lot"]) == []


def test_other_reported_matters_go_under_additional_information(ready):
    _report(ready, category="trash")
    text = base._text(services.resale_certificate(ready["obj"]))
    assert "unless otherwise stated here: None" in text
    extra = text.split("other notices and reported matters on file for the Unit")[1]
    assert "Trash and recycling (reported on " in extra[:300]


def test_the_issue_page_shows_what_the_certificate_will_state(client, ready):
    """The person issuing sees the records before pressing Issue, on the page
    they already use; an owner reading their request does not."""
    v = _report(ready)
    client.force_login(ready["treasurer"])
    page = client.get(reverse("resale_detail", args=[ready["obj"].pk])).content.decode()
    assert 'data-testid="resale-on-file"' in page
    assert "Item 10: " in page
    assert reverse("violation_detail", args=[v.pk]) in page
    client.force_login(ready["owner"])
    page = client.get(reverse("resale_detail", args=[ready["obj"].pk])).content.decode()
    assert 'data-testid="resale-on-file"' not in page
    assert "under review, no notice sent" not in page


def test_item_9_lists_every_policy_in_force(ready):
    """Two policies of one kind are both stated; an older term of the same
    policy that overlaps its renewal is stated once."""
    first = InsurancePolicy.objects.filter(starts_on__lte=TODAY, ends_on__gte=TODAY).first()
    before = len(resale.current_insurance(TODAY))
    common = {
        "kind": first.kind,
        "carrier": "Lakeview Mutual (test)",
        "coverage_cents": 100_000_000,
        "aggregate_cents": 200_000_000,
        "starts_on": TODAY - datetime.timedelta(days=30),
        "ends_on": TODAY + datetime.timedelta(days=300),
        "recorded_by": ready["board"],
    }
    InsurancePolicy.objects.create(**common, policy_number="LV-200 (test)")
    assert len(resale.current_insurance(TODAY)) == before + 1
    # The same policy's renewal term, already started: one line for it.
    InsurancePolicy.objects.create(
        **{**common, "starts_on": TODAY - datetime.timedelta(days=1)},
        policy_number="LV-200 (test)",
    )
    stated = resale.current_insurance(TODAY)
    assert len(stated) == before + 1
    assert [p["policy_number"] for p in stated].count("LV-200 (test)") == 1
    assert PolicyKind(first.kind).label in {p["kind"] for p in stated}


def test_an_upheld_record_put_right_before_it_is_closed_is_not_stated(ready):
    """The way off the certificate the page names: mark it cured."""
    v = _upheld(ready)
    assert UNAPPROVED in _item10(ready["obj"])
    v = compliance.VIOLATION.apply(v, "mark_cured", actor=ready["board"])
    assert UNAPPROVED not in _item10(ready["obj"])
    compliance.VIOLATION.apply(v, "close", actor=ready["board"])
    assert UNAPPROVED not in _item10(ready["obj"])


def test_a_record_closed_as_upheld_can_still_be_recorded_as_put_right(ready):
    """Closed out of habit: the board notes that it was put right, once, and the
    certificate stops stating it. The record stays closed."""
    v = compliance.VIOLATION.apply(_upheld(ready), "close", actor=ready["board"])
    assert UNAPPROVED in _item10(ready["obj"])
    closed_at = v.state_changed_at + datetime.timedelta(milliseconds=500)
    with pytest.raises(WorkflowError):
        compliance.VIOLATION.apply(v, "put_right", actor=ready["board"])  # the note says how
    v = compliance.VIOLATION.apply(
        v, "put_right", actor=ready["board"], note="The shed is gone (test)."
    )
    assert v.state_changed_at.date() == closed_at.date() and v.state_changed_at <= closed_at
    assert v.state == "closed" and UNAPPROVED not in _item10(ready["obj"])
    assert "put_right" not in [t.action for t in compliance.VIOLATION.available(v, ready["board"])]
