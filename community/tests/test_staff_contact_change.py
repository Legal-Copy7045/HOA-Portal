"""0.59.0: a board member (or anyone other than the person) who changes
someone else's email addresses or phones needs a fresh passkey or
authenticator-app check of their own (core/fresh_mfa.py); the person is told
at every email on file, a removed address and (when texts are set up) a
removed number; the audit has ids and counts only. Fictional data only."""

from __future__ import annotations

import time

import pytest
from django.core import mail
from django.urls import reverse

from audit.models import AuditEvent
from community import services
from community.models import ContactMethod, Person
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

OWNER_EMAIL = "pat.owner@example.org"
FRESH = [{"method": "mfa", "type": "totp", "at": 0.0}]


def _fresh_request(rf, user, *, fresh=True):
    request = rf.post("/")
    request.user = user
    at = time.time() if fresh else time.time() - 3600
    request.session = {"account_authentication_methods": [{**FRESH[0], "at": at}]}
    return request


def _fresh_client(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [{**FRESH[0], "at": time.time()}]
    session.save()


@pytest.fixture
def w():
    owner = make_member(lots=[LotFactory()], email=OWNER_EMAIL)
    with system_access("t"):
        person = Person.objects.get(user=owner)
        person.email = OWNER_EMAIL
        person.save(update_fields=["email"])
    return {
        "owner": owner,
        "person": person,
        "board": make_member(board=True),
        "other_owner": make_member(lots=[LotFactory()]),
    }


def _methods(person):
    with system_access("t"):
        return list(ContactMethod.objects.filter(person=person))


def test_the_board_is_refused_without_a_fresh_check(rf, w):
    for request in (None, _fresh_request(rf, w["board"], fresh=False)):
        with pytest.raises(services.StaffFreshCheckNeeded):
            services.add_contact_method(
                w["person"],
                kind="email",
                value="new.address@example.org",
                actor=w["board"],
                request=request,
            )
    # Another login's fresh session never counts for the board member.
    with pytest.raises(services.StaffFreshCheckNeeded):
        services.add_contact_method(
            w["person"],
            kind="email",
            value="new.address@example.org",
            actor=w["board"],
            request=_fresh_request(rf, w["other_owner"]),
        )
    assert _methods(w["person"]) == []
    events = AuditEvent.objects.filter(action="contact.staff_change_refused")
    assert events.count() == 3
    assert events.first().metadata == {"person_id": w["person"].pk, "reason": "not_fresh"}
    assert events.first().outcome == "denied"
    method = services.add_contact_method(
        w["person"], kind="phone", value="215-555-0110", phone_type="home", actor=SYSTEM
    )
    with pytest.raises(services.StaffFreshCheckNeeded):
        services.remove_contact_method(method, actor=w["board"])
    assert len(_methods(w["person"])) == 1


def test_an_added_email_tells_the_old_and_new_addresses(rf, w, django_capture_on_commit_callbacks):
    mail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        services.add_contact_method(
            w["person"],
            kind="email",
            value="new.address@example.org",
            actor=w["board"],
            request=_fresh_request(rf, w["board"]),
        )
    told = sorted(m.to[0] for m in mail.outbox if "contact details were changed" in m.subject)
    assert told == ["new.address@example.org", OWNER_EMAIL]
    body = next(m.body for m in mail.outbox if m.to == [OWNER_EMAIL])
    assert "an email address was added to your record" in body
    assert "new.address@example.org" not in body  # no address in the notice
    added = AuditEvent.objects.get(action="contact.method_added")
    assert added.metadata == {"kind": "email", "by_staff": True}
    notice = AuditEvent.objects.get(action="contact.staff_change_notice")
    assert notice.metadata == {
        "person_id": w["person"].pk,
        "kind": "email",
        "change": "added",
        "emails": 2,
        "texts": 0,
    }
    assert "example.org" not in str(notice.metadata) + str(added.metadata)
    assert notice.actor_id == w["board"].pk


def test_a_removed_email_tells_the_removed_address_too(rf, w, django_capture_on_commit_callbacks):
    method = services.add_contact_method(
        w["person"], kind="email", value="old.address@example.org", actor=SYSTEM
    )
    mail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        services.remove_contact_method(
            method, actor=w["board"], request=_fresh_request(rf, w["board"])
        )
    told = sorted(m.to[0] for m in mail.outbox if "contact details were changed" in m.subject)
    assert told == ["old.address@example.org", OWNER_EMAIL]
    assert AuditEvent.objects.get(action="contact.method_removed").metadata == {
        "kind": "email",
        "by_staff": True,
    }


def test_a_removed_phone_is_texted_when_texts_are_set_up(
    rf, w, monkeypatch, django_capture_on_commit_callbacks
):
    from comms import sms

    sent = []

    class Provider:
        def send(self, number, body):
            sent.append((number, body))

    monkeypatch.setattr(sms, "available", lambda request=None: True)
    monkeypatch.setattr(sms, "can_send", lambda: True)
    monkeypatch.setattr(sms, "provider", lambda: Provider())
    method = services.add_contact_method(
        w["person"], kind="phone", value="215-555-0110", phone_type="mobile", actor=SYSTEM
    )
    mail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        services.remove_contact_method(
            method, actor=w["board"], request=_fresh_request(rf, w["board"])
        )
    assert [n for n, _b in sent] == ["+12155550110"]
    assert "555" not in sent[0][1]  # the text carries no number
    assert [m.to for m in mail.outbox if "contact details were changed" in m.subject] == [
        [OWNER_EMAIL]
    ]
    notice = AuditEvent.objects.get(action="contact.staff_change_notice")
    assert notice.metadata["texts"] == 1 and notice.metadata["change"] == "removed"


def test_the_persons_own_change_needs_no_board_check_and_is_not_by_staff(
    w, django_capture_on_commit_callbacks
):
    mail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        services.add_contact_method(
            w["person"], kind="email", value="mine@example.org", actor=w["owner"]
        )
    assert AuditEvent.objects.get(action="contact.method_added").metadata == {"kind": "email"}
    assert not AuditEvent.objects.filter(action="contact.staff_change_notice").exists()
    assert not [m for m in mail.outbox if "contact details were changed" in m.subject]


def test_another_owner_cannot_change_someone_elses_details_even_when_fresh(rf, client, w):
    """Cross-owner: refused before any fresh check (PermissionDenied, 404 on
    the page), whatever their session."""
    with pytest.raises(services.PermissionDenied):
        services.add_contact_method(
            w["person"],
            kind="email",
            value="x@example.org",
            actor=w["other_owner"],
            request=_fresh_request(rf, w["other_owner"]),
        )
    method = services.add_contact_method(
        w["person"], kind="email", value="kept@example.org", actor=SYSTEM
    )
    _fresh_client(client, w["other_owner"])
    assert client.post(reverse("contact_method_remove", args=[method.pk])).status_code == 404
    assert len(_methods(w["person"])) == 1
    assert not AuditEvent.objects.filter(action="contact.staff_change_refused").exists()


def test_the_board_removing_from_the_page_asks_for_the_check_then_returns(client, w):
    method = services.add_contact_method(
        w["person"], kind="email", value="old.address@example.org", actor=SYSTEM
    )
    url = reverse("contact_method_remove", args=[method.pk])
    back = reverse("person_detail", args=[w["person"].pk])
    client.force_login(w["board"])
    response = client.post(url)
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("mfa_reauthenticate"))
    # After the check the change is finished on confirm/resume/, then back.
    assert "next=%2Fconfirm%2Fresume%2F" in response["Location"]
    from core import fresh_resume

    assert client.session[fresh_resume.SESSION_KEY]["back"] == back
    assert len(_methods(w["person"])) == 1
    _fresh_client(client, w["board"])
    response = client.post(url)
    assert response.status_code == 302 and response["Location"] == back
    assert _methods(w["person"]) == []
