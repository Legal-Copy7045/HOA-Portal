"""One owner by email is enough (owner 2026-12-07): "create a settings option
to allow communication to go to just the homeowner with an email address."

A governing rule, off by default, with the board's citation. On: a home
where at least one current owner gets an owner communication by email gets
no paper letter for its other owners, wherever they live; the per-home
record says "Emailed to one owner (rule <citation>)". A bounced email still
sends the letter to the home's owners. Off: each owner as before.
"""

from __future__ import annotations

import datetime
import html
from unittest import mock

import pytest
import time_machine
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from comms import owner_comms
from comms.models import (
    CommunicationDelivery,
    CommunicationRelease,
    Mailing,
)
from community import rules
from community import services as community
from community.models import ContactProfile, Lot, Ownership, Person
from community.tests.factories import PersonFactory, days_ago
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import special_assessments as sa_service
from ledger.tests.test_finance_gaps import w  # noqa: F401

pytestmark = pytest.mark.django_db

NOW = datetime.datetime(2026, 12, 7, 15, tzinfo=datetime.UTC)
DAY = datetime.date(2026, 12, 7)
RULE = "notices.one_owner_by_email_is_enough"
CITATION = "Declaration §14.2 (fictional)"


@pytest.fixture(autouse=True)
def _today():
    with time_machine.travel(NOW, tick=False), mock.patch("core.background._defer"):
        yield


def _person(user) -> Person:
    with system_access("t"):
        return Person.objects.get(user=user)


def _joint(w, *, elsewhere: bool = False):  # noqa: F811
    """Home 0: owner 0 agreed to email notices; a co-owner with no login and
    no email consent (paper as things stand). ``elsewhere``: the co-owner's
    mailing address is not the home's."""
    lot = w["lots"][0]
    with system_access("t"):
        ContactProfile.objects.update_or_create(
            person=_person(w["owners"][0]), defaults={"electronic_notice_consent": True}
        )
    co = PersonFactory(display_name="Casey Coowner")
    community.record_ownership(person=co, lot=lot, start_date=days_ago(100), actor=SYSTEM)
    if elsewhere:
        with system_access("t"):
            ContactProfile.objects.update_or_create(
                person=co,
                defaults={
                    "mail_to_home": False,
                    "mail_street": "77 Faraway Road",
                    "mail_city": "Othertown",
                    "mail_state": "PA",
                    "mail_zip": "19000",
                },
            )
    return lot, co


def _rule_on(actor=SYSTEM, citation=CITATION):
    community.set_rule(key=RULE, value="true", citation=citation, actor=actor)


def _send(w):  # noqa: F811
    sa = sa_service.levy(
        title="Pond dredging",
        purpose="Dredge the pond",
        total_cents=40_000,
        due_dates=[DAY + datetime.timedelta(days=30)],
        resolution_ref="Resolution 2026-20",
        actor=w["board"],
    )
    comm = sa_service.draft_notice(sa, actor=w["manager"])
    owner_comms.approve(comm, actor=w["board2"])
    return comm


def _rows(comm, **kw):
    with system_access("t"):
        return list(CommunicationDelivery.objects.filter(communication=comm, **kw))


def _letter_lots(comm) -> set[int]:
    release = owner_comms.release_of(comm)
    if release.mailing_id is None:
        return set()
    with system_access("t"):
        mailing = Mailing.objects.get(pk=release.mailing_id)
    return {int(g["lot"]) for g in mailing.groups}


# --- The rule -----------------------------------------------------------------------------


def test_the_rule_is_off_by_default_cited_and_on_the_notices_step(client, w):  # noqa: F811
    spec = rules.REGISTRY[RULE]
    assert spec.default == "false" and spec.group == "Notices"
    assert RULE not in rules.OPERATIONAL_KEYS  # a governing rule: it carries a citation
    assert rules.rule(RULE) is False
    help_text = spec.help
    assert "different mailing address" in help_text and "bounces" in help_text
    from community import setup

    assert RULE in {s.key for s in setup.rules_for("notices")}
    client.force_login(w["board"])
    page = html.unescape(client.get(reverse("setup_step", args=["notices"])).content.decode())
    assert spec.label in page
    assert setup.SKIP_NOTES["notices"]  # the step's one-line skip note


def test_only_the_board_changes_it_and_it_is_audited(w):  # noqa: F811
    for who in (w["manager"], w["owners"][1]):
        with pytest.raises(PermissionDenied):
            _rule_on(actor=who)
    _rule_on(actor=w["board"])
    value, citation = rules.rule_with_citation(RULE)
    assert value is True and citation == CITATION
    event = AuditEvent.objects.filter(action="community.rule_changed").latest("id")
    assert event.metadata == {"key": RULE, "has_citation": True}


# --- Off: each owner as before --------------------------------------------------------------


def test_off_every_owner_gets_their_own_notice(w):  # noqa: F811
    lot, co = _joint(w)
    comm = _send(w)
    [paper] = _rows(comm, person_id=co.pk, lot_id=lot.pk)
    assert paper.channel == "paper" and paper.mailing_id is not None
    assert lot.pk in _letter_lots(comm)
    release = owner_comms.release_of(comm)
    assert release.one_owner_rule is False and release.one_owner_citation == ""


# --- On: the emailed owner is the home's notice --------------------------------------------


def test_on_a_home_with_an_emailed_owner_gets_no_letter(client, w):  # noqa: F811
    lot, co = _joint(w)
    _rule_on()
    comm = _send(w)
    [emailed] = _rows(comm, person_id=_person(w["owners"][0]).pk, lot_id=lot.pk)
    [left] = _rows(comm, person_id=co.pk, lot_id=lot.pk)
    assert emailed.channel == "email"
    assert left.channel == "none" and left.reason == "one_owner" and left.mailing_id is None
    assert lot.pk not in _letter_lots(comm)
    # Homes with nobody on email still get their letters.
    assert {w["lots"][1].pk, w["lots"][2].pk} <= _letter_lots(comm)
    release = owner_comms.release_of(comm)
    assert release.one_owner_rule is True and release.one_owner_citation == CITATION
    client.force_login(w["manager"])
    page = client.get(reverse("owner_communication", args=[comm.pk])).content.decode()
    assert f"Emailed to one owner (rule {CITATION})" in html.unescape(page)


def test_on_an_owner_at_another_mailing_address_gets_no_letter_either(w):  # noqa: F811
    lot, co = _joint(w, elsewhere=True)
    _rule_on()
    comm = _send(w)
    [left] = _rows(comm, person_id=co.pk, lot_id=lot.pk)
    assert left.channel == "none"
    assert lot.pk not in _letter_lots(comm)


def test_on_a_home_where_nobody_gets_email_still_gets_every_letter(w):  # noqa: F811
    _rule_on()
    with system_access("t"):
        ContactProfile.objects.filter(electronic_notice_consent=True).update(
            electronic_notice_consent=False
        )
    comm = _send(w)
    assert _rows(comm, channel="none") == []
    assert {lot.pk for lot in w["lots"]} <= _letter_lots(comm)


def test_on_a_bounced_email_sends_the_letter_to_the_homes_owners(client, w):  # noqa: F811
    lot, co = _joint(w)
    _rule_on()
    comm = _send(w)
    owner = _person(w["owners"][0])
    made = owner_comms.on_bounce(owner.pk, f"owner_comm:{comm.pk}")
    assert len(made) == 1
    with system_access("t"):
        copy = Mailing.objects.get(pk=made[0])
    people = {p for g in copy.groups for p in g["people"]}
    assert {g["lot"] for g in copy.groups} == {lot.pk}
    assert {owner.pk, co.pk} <= people  # every owner of the home
    [co_paper] = _rows(comm, person_id=co.pk, channel="paper")
    assert co_paper.reason == "bounced" and co_paper.mailing_id == copy.pk
    assert owner_comms.on_bounce(owner.pk, f"owner_comm:{comm.pk}") == []  # once
    client.force_login(w["manager"])
    page = html.unescape(
        client.get(reverse("owner_communication", args=[comm.pk])).content.decode()
    )
    assert "Emailed to one owner" not in page  # the letter's row replaces it


@pytest.mark.parametrize("path", ["send", "send, another home kept", "bounce"])
def test_on_the_co_owner_still_hears_when_the_emailed_owner_sold(w, path):  # noqa: F811
    lot, co = _joint(w)
    _rule_on()
    comm = _send(w)
    owner = _person(w["owners"][0])
    with system_access("t"):
        Ownership.objects.filter(person=owner, lot=lot).update(end_date=days_ago(1))
    if path == "send, another home kept":
        community.record_ownership(
            person=owner, lot=w["lots"][1], start_date=days_ago(50), actor=SYSTEM
        )
    if path != "bounce":
        owner_comms.deliver_now(comm)
    else:
        assert len(owner_comms.on_bounce(owner.pk, f"owner_comm:{comm.pk}")) == 1
    [co_paper] = _rows(comm, person_id=co.pk, channel="paper")
    with system_access("t"):
        copy = Mailing.objects.get(pk=co_paper.mailing_id)
    assert owner.pk not in {p for g in copy.groups for p in g["people"]}
    [gone] = _rows(comm, person_id=owner.pk, channel="paper")
    assert gone.mailing_id is None  # never called told


def test_a_co_owner_with_no_address_never_stops_the_others_letter(w):  # noqa: F811
    lot, co = _joint(w, elsewhere=True)
    other = PersonFactory(display_name="Morgan Coowner")
    community.record_ownership(person=other, lot=lot, start_date=days_ago(100), actor=SYSTEM)
    _rule_on()
    comm = _send(w)
    owner = _person(w["owners"][0])
    with system_access("t"):
        Ownership.objects.filter(person=owner, lot=lot).update(end_date=days_ago(1))
        Lot.objects.filter(pk=lot.pk).update(street_address="")  # still being built
    owner_comms.on_bounce(owner.pk, f"owner_comm:{comm.pk}")
    [told] = _rows(comm, person_id=co.pk, channel="paper")
    [missed] = _rows(comm, person_id=other.pk, channel="paper")
    assert told.mailing_id is not None and missed.mailing_id is None


def test_the_rule_as_it_was_at_release_is_kept(w):  # noqa: F811
    _joint(w)
    _rule_on()
    comm = _send(w)
    community.set_rule(key=RULE, value="false", citation="", actor=SYSTEM)
    with system_access("t"):
        release = CommunicationRelease.objects.get(communication=comm)
    assert release.one_owner_rule is True and release.one_owner_citation == CITATION


def test_owners_reach_none_of_it(client, w):  # noqa: F811
    _joint(w)
    _rule_on()
    comm = _send(w)
    client.force_login(w["owners"][1])
    assert client.get(reverse("owner_communication", args=[comm.pk])).status_code in (403, 404)


# --- Paper statements -------------------------------------------------------------------------


def test_paper_statements_follow_the_rule(w):  # noqa: F811
    from comms import paper_statements

    lot, co = _joint(w)
    community.set_rule(
        key="statements.paper_frequency", value="monthly", citation="t", actor=SYSTEM
    )
    community.set_rule(key="statements.paper_every_home", value="true", citation="t", actor=SYSTEM)
    period = paper_statements.current()
    # Off: the co-owner with no login gets a paper statement for the home.
    assert any(co.pk in g["people"] for g in paper_statements.recipients(period))
    assert paper_statements.covered(period) == []
    _rule_on()
    # On: owner 0 gets the statement email, so the home gets no paper.
    assert not any(co.pk in g["people"] for g in paper_statements.recipients(period))
    assert paper_statements.covered(period) == [(lot.pk, [co.pk])]
    # One delivery choice (0.86.0): owner 0 chooses mail, so nobody in the
    # home gets the email and both owners get paper; nobody gets both.
    community.record_notice_choice(user=w["owners"][0], consent=False)
    kept = [g for g in paper_statements.recipients(period) if g["lot"].pk == lot.pk]
    people = {p for g in kept for p in g["people"]}
    assert people == {_person(w["owners"][0]).pk, co.pk}
    assert paper_statements.covered(period) == []
