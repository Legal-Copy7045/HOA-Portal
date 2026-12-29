"""The portal asks vendors for certificates and W-9s and reminds them (D-VENDOR-CHASE):
off until the board turns it on, never a vendor that needs no such document, two
reminders, then a person. Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.db.models import Max
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.my_items import items_for
from core.policy import SYSTEM
from operations import standing, vendor_chase
from operations import vendor_onboarding as vo
from operations.models import (
    ExpenseCategory,
    Invoice,
    OnboardingLink,
    OnboardingRound,
    RoundStatus,
    Vendor,
)
from operations.standing_specs import REMINDERS
from operations.tests.standing_helpers import turn_on
from operations.tests.vendor_helpers import enable, fill_and_submit

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()


def days(n: int) -> datetime.date:
    return TODAY + datetime.timedelta(days=n)


@pytest.fixture
def w(settings):
    enable(settings)
    out = {
        "b1": make_member(board=True),
        "b2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "owner": make_member(lots=[LotFactory()]),
    }
    out["vendor"] = Vendor.objects.create(
        name="Pond Pros (demo)",
        email="vendor@example.test",
        insurance_expires_on=days(10),
        w9_on_file=True,
    )
    return out


def on(w, every=7):
    return turn_on(REMINDERS, by=w["b1"], second=w["b2"], limits={"every_days": every})


def rounds(vendor):
    return OnboardingRound.objects.filter(vendor=vendor)


def send_links():
    """What the worker does with each new link."""
    for link in OnboardingLink.objects.filter(token_hash="", ended_at__isnull=True):  # nosec B106
        vo.send_link_email(link.pk)


def age(rnd, by: int):
    """The round's emails went out ``by`` days earlier."""
    for link in rnd.links.all():
        OnboardingLink.objects.filter(pk=link.pk).update(
            created_at=link.created_at - datetime.timedelta(days=by)
        )


def approved_type(vendor, vendor_type, w):
    """The board approved the vendor's kind of work."""
    from operations.models import VendorProfile
    from operations.onboarding_models import ProfileStatus, RoundMode

    VendorProfile.objects.create(
        vendor=vendor,
        status=ProfileStatus.ACTIVE,
        vendor_type=vendor_type,
        approved_at=timezone.now(),
        coi_expires_on=vendor.insurance_expires_on,
    )
    rnd = OnboardingRound.objects.create(vendor=vendor, mode=RoundMode.FULL, created_by=w["b1"])
    OnboardingRound.objects.filter(pk=rnd.pk).update(
        status=RoundStatus.APPROVED, created_at=timezone.now() - datetime.timedelta(days=300)
    )


def paid(vendor, w):
    category = ExpenseCategory.objects.create(code="5990", name="Pond (demo)")
    return Invoice.objects.create(
        vendor=vendor,
        category=category,
        number="1",
        invoice_date=TODAY,
        amount_cents=10000,
        state="approved",
        entered_by=w["b1"],
    )


# --- Off, and whom it asks --------------------------------------------------------------


def test_off_until_the_board_turns_it_on(w):
    assert vendor_chase.run() == {"asked": 0, "reminded": 0, "closed": 0}
    assert not rounds(w["vendor"]).exists()
    standing.propose(REMINDERS, limits={"every_days": 7}, actor=w["b1"])
    vendor_chase.run()  # proposed is not approved
    assert not rounds(w["vendor"]).exists()


def test_a_certificate_running_out_is_asked_for_before_it_does(w):
    on(w)
    assert vendor_chase.run()["asked"] == 1
    rnd = rounds(w["vendor"]).get()
    assert rnd.items == ["coi_gl"] and rnd.created_by is None
    send_links()
    message = mail.outbox[-1]
    assert message.to == ["vendor@example.test"]
    assert "certificate of general liability insurance" in message.body
    assert f"{days(10):%B} {days(10).day}, {days(10).year}" in message.body
    assert "a signed IRS Form W-9" not in message.body and not message.subject.startswith(
        "Reminder"
    )
    assert vendor_chase.run()["asked"] == 0  # once


@pytest.mark.parametrize(
    "change",
    [
        {"active": False},
        {"email": ""},
        {"insurance_expires_on": days(300)},
        {"insurance_expires_on": days(-90)},  # long expired: a person looks first
        {"insurance_expires_on": None},
    ],
)
def test_who_is_not_asked(w, change):
    on(w)
    Vendor.objects.filter(pk=w["vendor"].pk).update(**change)
    assert vendor_chase.run()["asked"] == 0


@pytest.mark.parametrize("vendor_type", ["online"])
def test_a_vendor_marked_as_needing_no_documents_is_never_chased(w, vendor_type):
    """The owner's rule (2026-12-24)."""
    on(w)
    Vendor.objects.filter(pk=w["vendor"].pk).update(w9_on_file=False)
    w["vendor"].refresh_from_db()
    approved_type(w["vendor"], vendor_type, w)
    paid(w["vendor"], w)
    assert vendor_chase.run()["asked"] == 0
    assert not rounds(w["vendor"]).filter(mode="update").exists()


def test_a_missing_w9_and_the_certificate_go_in_one_request(w):
    on(w)
    Vendor.objects.filter(pk=w["vendor"].pk).update(w9_on_file=False)
    paid(w["vendor"], w)
    vendor_chase.run()
    rnd = rounds(w["vendor"]).get()
    assert set(rnd.items) == {"w9", "coi_gl"}
    send_links()
    assert "a signed IRS Form W-9" in mail.outbox[-1].body and "certificate" in mail.outbox[-1].body


def test_a_request_a_person_called_off_is_not_repeated(w):
    on(w)
    vendor_chase.run()
    rnd = rounds(w["vendor"]).get()
    vo.cancel_round(rnd, actor=w["b1"])
    past = timezone.now() - datetime.timedelta(days=60)
    OnboardingRound.objects.filter(pk=rnd.pk).update(created_at=past)
    assert vendor_chase.run()["asked"] == 0


def test_a_certificate_set_aside_is_not_asked_for(w):
    from documents import renewals

    on(w)
    renewals.set_aside(
        renewals.VENDOR,
        w["vendor"].pk,
        deadline=days(10),
        action="handled",
        note="No longer works here",
        actor=w["b1"],
    )
    assert vendor_chase.run()["asked"] == 0


def test_nothing_goes_out_while_mail_is_on_hold(w, monkeypatch):
    from comms import mailhold

    on(w)
    monkeypatch.setattr(mailhold, "active", lambda: True)
    assert vendor_chase.run()["asked"] == 0


# --- Reminders, then a person -----------------------------------------------------------


def test_two_reminders_then_my_items(w):
    on(w)
    vendor_chase.run()
    rnd = rounds(w["vendor"]).get()
    send_links()
    age(rnd, 6)
    assert vendor_chase.run()["reminded"] == 0  # not yet a week
    for n in (1, 2):
        age(rnd, 7)
        assert vendor_chase.run()["reminded"] == 1
        send_links()
        assert mail.outbox[-1].subject.startswith("Reminder: ")
        assert "This is a reminder" in mail.outbox[-1].body
        assert rnd.links.count() == n + 1
        sent = rnd.links.aggregate(at=Max("sent_at"))["at"]
        assert vendor_chase.recent()[0][0] == sent  # Automations' "Last ran": it did something
    assert not vendor_chase.my_items(w["b1"])
    age(rnd, 7)
    assert vendor_chase.run() == {"asked": 0, "reminded": 0, "closed": 0}
    assert rnd.links.count() == 3
    mine = [i for i in items_for(w["b1"]) if "Pond Pros" in i.title]
    assert [i.title for i in mine] == ["Pond Pros (demo) hasn't sent its insurance certificate"]
    assert mine[0].url == reverse("vendor_onboarding_review", args=[rnd.pk])
    assert not [i for i in items_for(w["owner"]) if "Pond Pros" in i.title]


def test_people_are_not_asked_meanwhile_and_are_again_once_it_is_off(w):
    before = [i.title for i in items_for(w["b1"]) if "Pond Pros" in i.title]
    assert before
    approval = on(w)
    assert not [i for i in items_for(w["b1"]) if "Pond Pros" in i.title]  # it asks this morning
    vendor_chase.run()
    assert not [i for i in items_for(w["b1"]) if "Pond Pros" in i.title]
    standing.stop(approval.pk, actor=w["b2"])
    assert [i.title for i in items_for(w["b1"]) if "Pond Pros" in i.title]


def test_renewal_reminder_emails_leave_out_what_the_portal_asks_for(w):
    from documents import renewals

    on(w)
    assert w["vendor"].pk in vendor_chase.handled_vendors()
    left = renewals._left_for_people(renewals.due(TODAY), TODAY)
    assert not [r for r in left if r.kind == renewals.VENDOR]


def test_a_request_no_longer_needed_is_closed(w):
    on(w)
    vendor_chase.run()
    Vendor.objects.filter(pk=w["vendor"].pk).update(insurance_expires_on=days(365))
    from operations.models import VendorProfile

    VendorProfile.objects.filter(vendor=w["vendor"]).update(coi_expires_on=days(365))
    assert vendor_chase.run()["closed"] == 1
    assert rounds(w["vendor"]).get().status == RoundStatus.CANCELLED


def test_an_answer_stops_the_reminders_and_waits_for_the_board(w):
    on(w)
    vendor_chase.run()
    rnd = rounds(w["vendor"]).get()
    fill_and_submit(rnd)
    age(rnd, 30)
    assert vendor_chase.run()["reminded"] == 0
    assert [i for i in items_for(w["b1"]) if "Pond Pros" in i.title]


def test_a_request_a_person_made_is_left_to_them(w):
    on(w)
    vo.request_update(w["vendor"], items=["coi_gl"], actor=w["b1"])
    rnd = rounds(w["vendor"]).get()
    send_links()
    assert "What we need" not in mail.outbox[-1].body
    age(rnd, 30)
    assert vendor_chase.run() == {"asked": 0, "reminded": 0, "closed": 0}


def test_the_job_is_paused_on_the_test_site(w, monkeypatch):
    from core import environment
    from operations import tasks

    on(w)
    monkeypatch.setattr(environment, "is_test", lambda: True)
    assert tasks.vendor_reminders(0) == 0
    assert not rounds(w["vendor"]).exists()


# --- The page ---------------------------------------------------------------------------


def test_the_vendors_page_shows_whom_the_portal_waits_for(w, client):
    client.force_login(w["b1"])
    assert b'data-testid="vendor-chase"' not in client.get(reverse("vendors")).content
    on(w)
    vendor_chase.run()
    assert "the email hasn't gone out yet" in client.get(reverse("vendors")).content.decode()
    send_links()
    page = client.get(reverse("vendors")).content.decode()
    assert 'data-testid="vendor-chase"' in page
    assert "Asked for its insurance certificate: 1 email" in page
    assert vendor_chase.recent()[0][1].startswith("Asked Pond Pros (demo) for its insurance")


def test_not_ready_says_why(w, settings):
    assert vendor_chase.not_ready() == ""
    settings.VENDOR_DOCUMENT_KEY = ""
    assert "key" in vendor_chase.not_ready()
    with pytest.raises(standing.StandingError, match="key that protects"):
        standing.propose(REMINDERS, limits={"every_days": 7}, actor=w["b1"])


# --- After the first review ---------------------------------------------------------------


def gave_up(w):
    """Three emails went out and nobody answered."""
    on(w)
    vendor_chase.run()
    rnd = rounds(w["vendor"]).get()
    for _ in range(2):
        send_links()
        age(rnd, 7)
        vendor_chase.run()
    send_links()
    age(rnd, 7)
    return rnd


def renewed(w):
    from operations.models import VendorProfile

    Vendor.objects.filter(pk=w["vendor"].pk).update(insurance_expires_on=days(365))
    VendorProfile.objects.filter(vendor=w["vendor"]).update(coi_expires_on=days(365))


def test_a_request_given_up_on_closes_when_the_certificate_comes_another_way(w):
    rnd = gave_up(w)
    renewed(w)
    assert vendor_chase.run()["closed"] == 1
    rnd.refresh_from_db()
    assert rnd.status == RoundStatus.CANCELLED and rnd.closed_by_portal
    assert not vendor_chase.unanswered()


def test_after_giving_up_the_boards_renewal_emails_resume_with_one_line_in_my_items(w):
    from documents import renewals

    gave_up(w)
    left = renewals._left_for_people(renewals.due(TODAY), TODAY)
    assert [r for r in left if r.kind == renewals.VENDOR]
    assert len([i for i in items_for(w["b1"]) if "Pond Pros" in i.title]) == 1


def test_with_onboarding_switched_off_people_are_asked_again(w, monkeypatch):
    on(w)
    vendor_chase.run()
    assert vendor_chase.handled_vendors() == {w["vendor"].pk}
    monkeypatch.setattr(vo, "_feature_on", lambda: False)
    assert vendor_chase.handled_vendors() == set()


def test_the_portal_never_cancels_a_form_the_vendor_sent_in(w):
    on(w)
    vendor_chase.run()
    rnd = rounds(w["vendor"]).get()
    OnboardingRound.objects.filter(pk=rnd.pk).update(status=RoundStatus.SUBMITTED)
    with pytest.raises(vo.OnboardingError):
        vo.cancel_round(rnd, actor=SYSTEM)
    vo.cancel_round(rnd, actor=w["b1"])
    rnd.refresh_from_db()
    assert rnd.status == RoundStatus.CANCELLED and not rnd.closed_by_portal


def test_only_what_is_still_missing_is_asked_for_again(w):
    Vendor.objects.filter(pk=w["vendor"].pk).update(w9_on_file=False)
    paid(w["vendor"], w)
    on(w)
    vendor_chase.run()
    rnd = rounds(w["vendor"]).get()
    assert set(rnd.items) == {"w9", "coi_gl"}
    renewed(w)
    vendor_chase.run()
    rnd.refresh_from_db()
    assert rnd.items == ["w9"] and rnd.status == RoundStatus.DRAFT


def test_its_own_closing_is_not_a_person_calling_it_off(w):
    on(w)
    vendor_chase.run()
    rnd = rounds(w["vendor"]).get()
    vo.cancel_round(rnd, actor=SYSTEM)
    OnboardingRound.objects.filter(pk=rnd.pk).update(
        created_at=timezone.now() - datetime.timedelta(days=40)
    )
    assert vendor_chase.run()["asked"] == 1


def test_emails_that_never_went_out_are_not_called_emails(w):
    on(w)
    vendor_chase.run()
    rnd = rounds(w["vendor"]).get()
    for _ in range(2):
        age(rnd, 7)
        vendor_chase.run()
    age(rnd, 7)
    (item,) = vendor_chase.my_items(w["b1"])
    assert "could not be sent" in item.detail


def test_the_next_email_goes_while_the_last_link_still_works(w):
    with pytest.raises(standing.StandingError, match="14 days"):
        standing.propose(REMINDERS, limits={"every_days": 15}, actor=w["b1"])
    standing.propose(REMINDERS, limits={"every_days": 14}, actor=w["b1"])


def test_calling_off_an_old_request_counts_from_that_day(w):
    on(w)
    vendor_chase.run()
    rnd = rounds(w["vendor"]).get()
    long_ago = timezone.now() - datetime.timedelta(days=220)
    OnboardingRound.objects.filter(pk=rnd.pk).update(created_at=long_ago)
    vo.cancel_round(rnd, actor=w["b1"])
    assert vendor_chase.run()["asked"] == 0
    called_off = timezone.now() - datetime.timedelta(days=60)
    OnboardingRound.objects.filter(pk=rnd.pk).update(status_changed_at=called_off)
    assert vendor_chase.run()["asked"] == 0


def test_the_first_email_that_goes_out_is_no_reminder(w):
    on(w)
    vendor_chase.run()
    rnd = rounds(w["vendor"]).get()  # its first email never went out
    age(rnd, 7)
    assert vendor_chase.run()["reminded"] == 1
    vo.send_link_email(rnd.links.order_by("-pk").first().pk)
    assert "eminder" not in mail.outbox[-1].subject + mail.outbox[-1].body


def test_a_shorter_link_life_set_later_brings_the_next_email_forward(w):
    from community import services as community

    on(w, every=14)
    vendor_chase.run()
    rnd = rounds(w["vendor"]).get()
    community.set_rule(key="vendor.onboarding_link_days", value="5", citation="R-1", actor=w["b1"])
    age(rnd, 5)
    assert vendor_chase.run()["reminded"] == 1


def test_while_mail_is_on_hold_people_hear_of_the_certificate(w, monkeypatch):
    from comms import mailhold

    on(w)
    vendor_chase.run()
    assert w["vendor"].pk in vendor_chase.handled_vendors()
    monkeypatch.setattr(mailhold, "active", lambda: True)
    assert w["vendor"].pk not in vendor_chase.handled_vendors()
    assert w["vendor"].pk not in vendor_chase.handled_vendors(with_unanswered=True)


def test_a_form_the_board_sent_back_is_no_reminder(w):
    on(w)
    vendor_chase.run()
    rnd = rounds(w["vendor"]).get()
    send_links()
    OnboardingRound.objects.filter(pk=rnd.pk).update(status=RoundStatus.RETURNED)
    rnd.refresh_from_db()
    assert vo._what_it_asks(rnd.links.get()) == ("", "")


def test_who_changed_the_vendors_email_does_not_approve_the_answer_alone(w, settings):
    """Nobody asked for it by name, so the one who redirected it counts as having asked."""
    from operations import services

    on(w)
    services.save_vendor(
        vendor=w["vendor"], name=w["vendor"].name, email="other@example.test", actor=w["b1"]
    )
    vendor_chase.run()
    rnd = rounds(w["vendor"]).get()
    assert rnd.created_by_id is None
    assert vo.started_by(rnd, w["b1"]) and not vo.started_by(rnd, w["b2"])
    assert vo._own_part(rnd, w["b1"]).startswith("You changed this vendor's")
    # Both did: with nobody else to ask, neither waits for the other.
    services.save_vendor(
        vendor=w["vendor"],
        name=w["vendor"].name,
        email="other@example.test",
        address="1 Example Way",
        actor=w["b2"],
    )
    assert not vo.started_by(rnd, w["b1"]) and not vo.started_by(rnd, w["b2"])
