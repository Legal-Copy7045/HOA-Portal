"""An owner's first day, after activating (catch-up #663 to #672): the first letter for
owners already here, the setup steps' texts and paying words, and what the list of
extras is called."""

from __future__ import annotations

import datetime

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils import timezone

from accounts.models import PhoneSignIn
from audit.models import AuditEvent
from comms import sms
from comms.models import SmsVerification
from community import checklist, owner_setup_views, settings_compare, welcome_letter
from community import services as community
from community.models import GoverningRule, OwnerSetupProgress, Person
from community.tests.factories import LotFactory, days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

NUMBER = "+12025550123"


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture
def owner(client):
    user = make_member(lots=[LotFactory()])
    client.force_login(user)
    return user


def _first_charge(day):
    with system_access("test"):
        GoverningRule.objects.update_or_create(
            key="golive.first_charge_on",
            defaults={"value": day.isoformat(), "citation": "Board resolution (test)"},
        )


def _ahead():
    _first_charge(timezone.localdate() + datetime.timedelta(days=60))


def _new_owner(lot, days):
    person = community.record_person(display_name="Morgan Lee (demo)", email="", actor=SYSTEM)
    community.record_ownership(person=person, lot=lot, start_date=days_ago(days), actor=SYSTEM)
    return person


# --- The first letter for owners already here (#664, D-LAUNCH-LETTER) ------------------


@pytest.mark.parametrize(
    ("days", "ahead", "kind"),
    [(400, False, "launch"), (10, False, "owner"), (10, True, "launch")],
)
def test_who_gets_the_letter_for_owners_already_here(days, ahead, kind):
    if ahead:
        _ahead()
    lot = LotFactory()
    assert welcome_letter.invitation_kind(_new_owner(lot, days), lot) == kind


def test_a_buyer_before_the_first_charge_is_welcomed():
    _ahead()
    lot = LotFactory()
    seller = _new_owner(lot, 700)
    with system_access("test"):
        row = seller.ownerships.get()
    community.end_ownership(ownership=row, end_date=days_ago(5), actor=SYSTEM)
    assert welcome_letter.invitation_kind(_new_owner(lot, 5), lot) == "owner"


def _compared_words():
    return settings_compare.BY_KEY["wording"].collect(settings_compare._Words("0" * 32))


def test_the_boards_own_welcome_letter_is_used_until_it_saves_the_other(board):
    lot = LotFactory()
    person = _new_owner(lot, 400)
    welcome_letter.save(subject="Hello", body="Our own words.", actor=board)
    assert welcome_letter.invitation_kind(person, lot) == "owner"
    # Compare portals reads the words those owners really get, not the unused default (SIR-506).
    marks = _compared_words()
    assert marks["welcome.launch"]["raw"] == marks["welcome.owner"]["raw"]
    welcome_letter.save(subject="Hi", body="Now online.", actor=board, kind="launch")
    assert welcome_letter.invitation_kind(person, lot) == "launch"
    marks = _compared_words()
    assert marks["welcome.launch"]["raw"] != marks["welcome.owner"]["raw"]
    assert AuditEvent.objects.filter(action="welcome.launch_letter_saved").count() == 1


def test_the_letters_page_saves_and_previews_it(client, board):
    client.force_login(board)
    page = client.get(reverse("letters_settings")).content.decode()
    assert 'data-testid="welcome-letter-launch"' in page
    client.post(
        reverse("letters_settings"),
        {"section": "welcome_launch", "subject": "Hi", "body": "Now online at {portal_address}."},
    )
    assert welcome_letter.current("launch")[0] == "Hi"
    assert welcome_letter.current("owner")[2] is None
    preview = client.get(reverse("welcome_letter_preview"), {"kind": "launch"})
    assert preview["Content-Type"] == "application/pdf"


def test_an_owner_already_here_is_not_welcomed_to_the_neighborhood_after_activating(client):
    user = make_member(lots=[LotFactory()])
    with system_access("test"):
        Person.objects.get(user=user).ownerships.update(start_date=days_ago(400))
    client.force_login(user)
    assert 'data-testid="welcome-letter"' not in client.get(reverse("welcome")).content.decode()


def test_on_paper_a_line_about_a_button_is_left_out():
    paper = welcome_letter.CODE_ON_NEXT_PAGE
    place = welcome_letter._place_signup
    raw = ["Hello.", "Click the button below:", "{signup}", "Thank you."]
    assert place(raw, paper) == ["Hello.", paper, "Thank you."]
    ours = ["Hello.", welcome_letter.SIGNUP_LEAD, "{signup}", "Thank you."]
    assert place(ours, paper) == ["Hello.", welcome_letter.SIGNUP_LEAD, paper, "Thank you."]
    assert place(raw, "BUTTON")[1:3] == ["Click the button below:", "BUTTON"]


def test_the_board_is_sent_to_the_letter_most_owners_get(board):
    assert welcome_letter.editor_anchor() == "#welcome-letter"
    # No first charge ahead: what most owners still without a login get (SIR-501).
    here = _new_owner(LotFactory(), 400)
    assert welcome_letter.editor_anchor() == "#welcome-letter-launch"
    _new_owner(LotFactory(), 10)
    assert welcome_letter.editor_anchor() == "#welcome-letter"
    # Counted by person: an owner of two homes gets one letter.
    community.record_ownership(
        person=here, lot=LotFactory(), start_date=days_ago(400), actor=SYSTEM
    )
    assert welcome_letter.editor_anchor() == "#welcome-letter"
    # A home on each side of the 90 days: the older one decides, as in the email.
    also = _new_owner(LotFactory(), 400)
    community.record_ownership(person=also, lot=LotFactory(), start_date=days_ago(10), actor=SYSTEM)
    assert welcome_letter.editor_anchor() == "#welcome-letter-launch"
    _ahead()
    assert welcome_letter.editor_anchor() == "#welcome-letter-launch"


def test_the_default_letter_leads_with_activating_and_says_the_day_in_words():
    lot = LotFactory()
    person = _new_owner(lot, 400)
    _subject, paras = welcome_letter.rendered(person, lot, kind="launch", signup="BUTTON")
    text = "\n".join(paras)
    assert paras.index("BUTTON") <= 3 and "{" not in text
    assert "neighborhood" not in text and "due on the 1st of each month" in text


# --- How should we reach you? (#667) -----------------------------------------------------


@pytest.fixture
def texts(monkeypatch):
    monkeypatch.setattr(sms, "available", lambda request=None: True)
    monkeypatch.setattr(sms, "can_send", lambda: True)


def _signin_phone(user, *, ago, channel="sms"):
    with system_access("test"):
        PhoneSignIn.objects.create(
            user=user,
            number=NUMBER,
            usable_from=timezone.now(),
            last_verified_at=timezone.now() - ago,
        )
        AuditEvent.objects.create(
            action="phone_signin.code_sent",
            actor=user,
            target_type="accounts.user",
            target_id=str(user.pk),
            occurred_at=timezone.now() - ago - datetime.timedelta(minutes=1),
            metadata={"channel": channel, "purpose": "signin", "checks_off": False},
        )


def _reach(client, **data):
    return client.post(reverse("owner_setup_step", args=["reach"]), data)


def _said(response):
    return " ".join(str(m) for m in get_messages(response.wsgi_request))


def _texts_on(user):
    with system_access("test"):
        return Person.objects.get(user=user).contact.sms_opt_in


def test_the_number_confirmed_for_signing_in_needs_no_second_code(
    client, owner, texts, monkeypatch
):
    monkeypatch.setattr(sms, "start_verification", lambda **k: pytest.fail("a second code"))
    _signin_phone(owner, ago=datetime.timedelta(minutes=5))
    response = _reach(client, action="next", delivery="email", texts="on", number=NUMBER)
    assert response["Location"] == reverse("owner_setup_step", args=["pay"])
    assert "Urgent texts will go to" in _said(response) and _texts_on(owner)
    assert AuditEvent.objects.filter(action__in=["sms.opted_in", "sms.number_changed"]).exists()


@pytest.mark.parametrize(
    ("ago", "typed"),
    [(datetime.timedelta(hours=2), NUMBER), (datetime.timedelta(0), "+12025550199")],
)
def test_another_or_an_older_number_still_gets_a_code(owner, texts, ago, typed):
    _signin_phone(owner, ago=ago)
    assert sms.turn_on_with_signin_number(user=owner, number=typed) == ""


def test_a_number_confirmed_by_a_call_gets_a_code_by_text(owner, texts):
    _signin_phone(owner, ago=datetime.timedelta(minutes=5), channel="call")
    assert sms.turn_on_with_signin_number(user=owner, number=NUMBER) == ""


def test_the_shortcut_ends_a_code_waiting_for_another_number(owner, texts):
    _signin_phone(owner, ago=datetime.timedelta(minutes=5))
    now = timezone.now()
    with system_access("test"):
        SmsVerification.objects.create(
            user=owner,
            number="+12025550199",
            code_hash="x",
            created_at=now,
            expires_at=now + datetime.timedelta(minutes=10),
        )
    assert sms.turn_on_with_signin_number(user=owner, number=NUMBER) == NUMBER
    assert sms.pending(owner) is None


def test_while_a_code_waits_the_page_keeps_its_number_and_no_try_is_lost(client, owner, texts):
    _signin_phone(owner, ago=datetime.timedelta(minutes=5))
    now = timezone.now()
    with system_access("test"):
        waiting = SmsVerification.objects.create(
            user=owner,
            number="+12025550199",
            code_hash="x",
            created_at=now,
            expires_at=now + datetime.timedelta(minutes=10),
        )
    page = client.get(reverse("owner_setup_step", args=["reach"])).content.decode()
    box = page.split('id="id_text_number"', 1)[1].split(">", 1)[0]
    assert "555-0199" in box and page.index('value="next"') < page.index('value="verify_text"')
    assert "Type the code" in _said(_reach(client, action="verify_text", code=""))
    # Another number typed beside the code: the code never turns texts on for the first one.
    said = _said(_reach(client, action="next", code="123456", number=NUMBER))
    assert "That code is for your number ending in 0199" in said
    waiting.refresh_from_db()
    assert waiting.attempts == 0


def test_continue_takes_the_code_and_the_choice_above_it(client, owner, texts, monkeypatch):
    seen = {}
    monkeypatch.setattr(sms, "confirm", lambda **k: seen.update(k) or NUMBER)
    response = _reach(client, action="next", delivery="post", code="123456")
    assert response["Location"] == reverse("owner_setup_step", args=["pay"])
    assert seen["code"] == "123456" and seen["urgent"] is True
    with system_access("test"):
        profile = Person.objects.get(user=owner).contact
    assert profile.consent_changed_at is not None and not profile.electronic_notice_consent


def test_a_code_left_empty_says_texts_are_off(client, owner, texts, monkeypatch):
    monkeypatch.setattr(sms, "pending", lambda user: SmsVerification(number=NUMBER))
    response = _reach(client, action="next", delivery="email")
    assert "Urgent texts are off" in _said(response)


def test_picking_neither_email_nor_mail_is_said(client, owner):
    assert "You didn't pick" not in _said(_reach(client, action="skip"))
    assert "You didn't pick email or mail" in _said(_reach(client, action="next"))


# --- Paying (#663, owner 2026-12-24: nothing about checks before the first charge) --------


def test_checks_are_not_mentioned_before_the_first_charge(client, owner, monkeypatch):
    monkeypatch.setattr("payments.services.checks_accepted", lambda request=None: False)
    line = "no longer accepts checks"
    step = reverse("owner_setup_step", args=["pay"])
    assert line in client.get(step).content.decode()
    _ahead()
    page = client.get(step).content.decode()
    assert line not in page and "until" not in page.split('class="wizard-foot"')[0].lower()
    assert "way you do today" in page


def test_a_practice_run_follows_the_same_rule(monkeypatch):
    monkeypatch.setattr("payments.services.checks_accepted", lambda request=None: False)
    assert owner_setup_views._no_checks_line(None) is True
    _ahead()
    assert owner_setup_views._no_checks_line(None) is False


# --- Counting the steps, and what is left (#670) ------------------------------------------


def test_the_steps_count_on_from_activating(client, owner):
    session = client.session
    session["setup_steps_done"] = 3
    session.save()
    page = client.get(reverse("owner_setup_step", args=["home"])).content.decode()
    assert "Step 4 of 6" in page
    page = client.__class__()
    page.force_login(owner)
    assert "Step 1 of 3" in page.get(reverse("owner_setup_step", args=["home"])).content.decode()


def test_after_all_set_the_list_is_more_to_set_up(owner, board):
    assert checklist.list_name(owner) == "Finish setting up"
    with system_access("test"):
        for user in (owner, board):
            OwnerSetupProgress.objects.create(
                person=Person.objects.get(user=user), finished_at=timezone.now()
            )
    assert checklist.list_name(owner) == "More to set up"
    assert checklist.list_name(board) == "Finish setting up"  # a board member has duties


def test_my_items_counts_as_the_getting_started_page_does(client, owner):
    found = checklist.for_dashboard(owner)
    item = next(i for i in checklist.my_items(owner) if "done" in i.title)
    assert item.title == f"{found.name} · {found.done} of {found.total} done"
    page = client.get(reverse("getting_started")).content.decode()
    assert f"{found.done} of {found.total} done" in page
