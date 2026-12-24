"""D-ARC-SENDER (owner 2026-12-24): who emailed a paper ARC form, shown to the
person who checks it: the requester, a homeowner or an unknown email address.
A note only: nothing is blocked, counted or logged. Fictional data only."""

from __future__ import annotations

import logging

import pytest
from django.urls import reverse

from arc import paper, signoffs
from arc.models import SignoffResponse
from arc.tests import test_paper_inbox
from arc.tests.test_paper_inbox import (
    AUTH_OK,
    NEIGHBOR_ADDR,
    REVIEWER_ADDR,
    deliver,
    emails,
    raw_email,
    received,
    ref_of,
    scan_png,
    scans,
)
from audit.models import AuditEvent
from comms.models import InboxAuth
from community import services as community
from community.models import ContactKind
from community.tests.factories import LotFactory, days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

w = test_paper_inbox.w  # the fixture: a request with two neighbors asked
STRANGER = "someone.else@mail.example"


def shown(client, w, who="reviewer"):
    client.force_login(w[who])
    return client.get(reverse("arc_detail", args=[w["req"].pk])).content.decode()


def note(client, w, who="reviewer"):
    """The one sender note on the request page: ``(kind, words, stands out)``."""
    from lxml import html

    (found,) = html.fromstring(shown(client, w, who)).xpath('//*[@data-testid="paper-sender"]')
    words = " ".join(found.text_content().split())
    return found.get("data-sender"), words, "alert" in found.get("class").split()


def test_the_requester_stands_out_and_the_form_still_counts(client, w):
    scan = received(w, sender=w["applicant"].email)
    kind, words, stands_out = note(client, w)
    assert kind == "requester" and stands_out
    assert words.startswith("Sent in by the requester.")
    assert w["applicant"].person.display_name in words and w["applicant_lot"].label in words
    assert "signature is the neighbor's own" in words
    # A legitimate way to send it in: the same check records it.
    paper.confirm(scan, w["reviewer"], [paper.Row(w["right"].pk, "Pat Paper", _today(), False, "")])
    with system_access("t"):
        assert SignoffResponse.objects.filter(signoff=w["right"]).count() == 1


def _today() -> str:
    from django.utils import timezone

    return timezone.localdate().isoformat()


def test_a_co_owner_of_the_requesting_home_is_the_requester(client, w):
    co_owner = community.record_person(
        display_name="Casey Coowner", email="casey@mail.example", actor=SYSTEM
    )
    community.record_ownership(
        person=co_owner, lot=w["applicant_lot"], start_date=days_ago(30), actor=SYSTEM
    )
    received(w, sender="casey@mail.example")
    kind, words, _ = note(client, w)
    assert kind == "requester" and "Casey Coowner" in words


def test_a_neighbor_asked_is_a_homeowner_named_with_their_home(client, w):
    received(w, sender=NEIGHBOR_ADDR)
    kind, words, stands_out = note(client, w)
    assert kind == "homeowner" and not stands_out
    assert words.startswith("Sent in by a homeowner. Pat Paper, owner of ")
    with system_access("t"):
        assert w["right"].lot.label in words
    assert "on this request's list of neighbors" in words and "not on" not in words


def test_another_homeowner_is_said_not_to_be_one_of_the_neighbors(client, w):
    received(w, sender=w["outsider"].email)
    kind, words, _ = note(client, w)
    assert kind == "homeowner" and w["far_lot"].label in words
    assert "not on this request's list of neighbors" in words


def test_an_unknown_address_stands_out(client, w):
    received(w, sender=STRANGER)
    kind, words, stands_out = note(client, w)
    assert kind == "unknown" and stands_out
    assert words.startswith("Sent in from an unknown email address.")
    assert f"{STRANGER} is not on file" in words
    assert 'data-testid="paper-confirm-form"' in shown(client, w)  # never blocked


def test_an_address_the_mail_server_did_not_confirm_is_matched_to_nobody(client, w):
    sender = w["applicant"].email
    domain = sender.rpartition("@")[2]
    raw = raw_email(sender=sender, subject=f"Signed form {ref_of(w)}", files=scan_png(w)).replace(
        AUTH_OK.format(d=domain).encode(),
        b"mx.mailhost.example; spf=fail; dkim=none; dmarc=fail",
    )
    deliver(raw)
    assert scans()[0].email.auth == InboxAuth.NOT_CHECKED
    kind, words, stands_out = note(client, w)
    assert kind == "unknown" and stands_out
    assert "could not confirm it really came from there" in words
    assert "The sender's domain failed its check." in words
    assert w["applicant"].person.display_name not in words


@pytest.mark.parametrize(
    "who, role",
    [("manager", "the community manager"), ("board2", "a board member")],
)
def test_someone_known_who_owns_no_home_is_called_what_they_are(client, w, who, role):
    received(w, sender=w[who].email)
    kind, words, _ = note(client, w)
    assert kind == "known" and words.startswith(f"Sent in by {role}.")


@pytest.mark.parametrize(
    "contact, role",
    [(ContactKind.TENANT, "a tenant"), (ContactKind.AUTHORIZED, "a household member")],
)
def test_a_tenant_or_household_member_is_not_called_unknown(client, w, contact, role):
    person = community.record_person(
        display_name="Terry Tenant", email="terry@mail.example", actor=SYSTEM
    )
    with system_access("t"):
        account = w["applicant_lot"].accounts.active().get()
    community.add_account_contact(account, person=person, kind=contact, actor=SYSTEM)
    # Owning a home elsewhere does not hide that they live at the requesting one.
    community.record_ownership(
        person=person, lot=LotFactory(), start_date=days_ago(30), actor=SYSTEM
    )
    received(w, sender="terry@mail.example")
    kind, words, _ = note(client, w)
    assert kind == "known" and words.startswith(f"Sent in by {role}. Terry Tenant, {role} at ")
    assert "the home making the request" in words


def test_a_shared_address_names_both_and_the_requester_leads(client, w):
    from community.models import Person

    with system_access("t"):
        Person.objects.filter(pk=w["left_owner"].person.pk).update(email=w["applicant"].email)
    received(w, sender=w["applicant"].email)
    kind, words, _ = note(client, w)
    assert kind == "requester" and "(they share this address)" in words
    assert w["left_owner"].person.display_name in words


def test_only_people_who_may_check_the_form_see_who_sent_it(client, w):
    received(w, sender=STRANGER)
    for who in ("applicant", "left_owner", "recused_reviewer", "manager", "auditor", "outsider"):
        client.force_login(w[who])
        page = client.get(reverse("arc_detail", args=[w["req"].pk])).content.decode()
        assert 'data-testid="paper-sender"' not in page and STRANGER not in page, who
    assert STRANGER in shown(client, w, "board")


def test_the_sender_is_gone_once_checked_and_for_the_person_who_sent_it(client, w):
    scan = received(w, sender=REVIEWER_ADDR)
    assert 'data-testid="paper-sender"' not in shown(client, w)  # "You emailed this form yourself"
    assert 'data-testid="paper-own-email"' in shown(client, w)
    assert note(client, w, "board")[0] == "known"
    paper.keep_only(scan, w["board"])
    assert 'data-testid="paper-sender"' not in shown(client, w, "board")


def test_the_address_stays_out_of_logs_and_audit(client, w, caplog):
    with caplog.at_level(logging.DEBUG):
        scan = received(w, sender=STRANGER)
        assert STRANGER in shown(client, w)
        paper.keep_only(scan, w["reviewer"])
    assert STRANGER not in caplog.text
    assert not [e for e in AuditEvent.objects.all() if STRANGER in str(e.metadata)]


@pytest.mark.parametrize(
    "sender, kind, words",
    [
        ("outsider", "requester", "Sent in by the requester."),
        ("left_owner", "homeowner", "not an owner of the home it was printed for"),
        (None, "unknown", "Sent in from an unknown email address."),
    ],
)
def test_a_paper_application_says_who_sent_it(client, w, monkeypatch, sender, kind, words):
    from lxml import html

    ref = paper.issue_application_reference(w["far_lot"], w["outsider"].person, w["manager"])
    address = w[sender].email if sender else STRANGER
    deliver(raw_email(sender=address, subject=f"Application {ref.text}", files=scan_png(w)))
    client.force_login(w["board"])
    page = client.get(reverse("inbox_email", args=[emails()[0].pk])).content.decode()
    (found,) = html.fromstring(page).xpath('//*[@data-testid="paper-sender"]')
    text = " ".join(found.text_content().split())
    assert found.get("data-sender") == kind and words in text
    assert "Check that an owner of the home filled in and signed" in text
    # Only while it waits: once filed, a later sale must not reword it.
    monkeypatch.setattr("comms.inbox.current_state", lambda email: "filed")
    page = client.get(reverse("inbox_email", args=[emails()[0].pk])).content.decode()
    assert 'data-testid="paper-application"' in page and 'data-testid="paper-sender"' not in page


def test_an_owner_of_two_homes_is_named_with_the_one_that_matters(client, w):
    """The home next to the request, not whichever was recorded first."""
    first, second = LotFactory(), LotFactory()
    owner = make_member(lots=[first, second])
    signoffs.add_signoff_lot(w["req"], second, actor=w["board"])
    received(w, sender=owner.email)
    _, words, _ = note(client, w)
    assert second.label in words and first.label not in words
