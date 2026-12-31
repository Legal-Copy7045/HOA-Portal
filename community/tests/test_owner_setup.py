"""The owner setup wizard (D-OWNER-SETUP, owner 2026-12-19): full screen, four
short skippable steps for owners on the deed, progress recorded as times only,
and one reminder a week after stopping."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import owner_setup
from community.models import ContactProfile, OwnerSetupProgress
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def owner(client):
    user = make_member(lots=[LotFactory()])
    client.force_login(user)
    return user


def _row(user):
    with system_access("t"):
        return OwnerSetupProgress.objects.get(person__user=user)


def test_only_owners_on_the_deed(client):
    client.force_login(make_member(board=True))
    assert client.get(reverse("owner_setup")).status_code == 403


def test_it_starts_at_the_first_step_full_screen(client, owner):
    response = client.get(reverse("owner_setup"))
    assert response["Location"] == reverse("owner_setup_step", args=["home"])
    page = client.get(response["Location"]).content.decode()
    assert 'class="auth-card wizard-card"' in page
    assert 'id="sidebar"' not in page
    assert "Step 1 of 3" in page  # no helper step while the help assistant is off
    assert "Skip for now" in page


def test_the_steps_show_the_sign_in_background_on_desktop_and_phone(client, owner):
    """Owner 2026-12-19: "it should use the portal's background images" (the
    sign-in page's pictures, desktop and phone; the sign-in page's styling
    serves light and dark alike). Other signed-in pages keep none."""
    from community import branding
    from community.tests.factories import make_member as _member
    from community.tests.test_branding import _jpeg_with_gps

    board = _member(board=True)
    desktop = branding.set_login_background(_jpeg_with_gps((1920, 1080)), actor=board)
    phone = branding.set_login_background(
        _jpeg_with_gps((1080, 1920)), variant="phone", actor=board
    )
    desktop_url = reverse("login_background_image", args=[desktop.pk])
    phone_url = reverse("login_background_image", args=[phone.pk])
    for step in ("home", "reach", "pay"):
        page = client.get(reverse("owner_setup_step", args=[step])).content.decode()
        assert '<main id="main" class="auth has-bg">' in page, step
        assert f'media="(max-width: 700px)" srcset="{phone_url}' in page, step
        assert f'<img src="{desktop_url}"' in page, step
    assert client.get(phone_url).status_code == 200
    assert 'class="auth-bg"' not in client.get(reverse("my_profile")).content.decode()


def test_trying_the_steps_as_yourself_restarts_at_step_1_with_the_answers_kept(client):
    """Owner 2026-12-19: trying the steps from Invitations restarts every time
    instead of landing on You're all set; saved answers are shown and kept
    until a step is sent."""
    me = make_member(board=True, lots=[LotFactory()])
    client.force_login(me)
    for step in ("home", "reach", "pay"):
        client.post(reverse("owner_setup_step", args=[step]), {"action": "skip"})
    client.post(
        reverse("owner_setup_step", args=["reach"]), {"action": "next", "delivery": "email"}
    )
    before = _row(me)
    assert client.get(reverse("owner_setup"))["Location"].endswith("/done/")
    response = client.post(reverse("owner_setup_try"), {"scenario": "self"})
    response = client.get(response["Location"])
    assert response["Location"] == reverse("owner_setup_step", args=["home"])
    page = client.get(reverse("owner_setup_step", args=["reach"])).content.decode()
    assert 'value="email" checked' in page
    assert 'data-testid="wizard-practice"' not in page
    after = _row(me)
    assert (after.home_at, after.reach_at, after.pay_at) == (
        before.home_at,
        before.reach_at,
        before.pay_at,
    )


def test_a_practice_run_shows_the_chosen_situation_and_saves_nothing(client):
    """Owner 2026-12-19: "allow it to define what is being tried (new owner, no
    contact details, new owner with email address etc)". A board member with no
    home of their own can practice too; nothing is invited, chosen or recorded."""
    from accounts.models import Invitation

    me = make_member(board=True)
    client.force_login(me)
    page = client.get(reverse("owner_setup_try")).content.decode()
    for key in ("email", "bare", "coowner", "coowner_noemail", "covered"):
        assert f'data-testid="try-{key}"' in page
    assert 'data-testid="try-self"' not in page  # no home of their own
    first = client.post(reverse("owner_setup_try"), {"scenario": "coowner_noemail"})
    assert first["Location"] == reverse("owner_setup_step", args=["home"])
    page = client.get(first["Location"]).content.decode()
    assert 'data-testid="wizard-practice"' in page and "12 Practice Lane" in page
    assert "Invite Casey by email" in page and 'name="email"' in page
    with system_access("t"):
        invitations = Invitation.objects.count()
    client.post(
        reverse("owner_setup_step", args=["home"]),
        {"action": "invite", "person": "0", "email": "casey@example.com"},
    )
    with system_access("t"):
        assert Invitation.objects.count() == invitations
    page = client.get(reverse("owner_setup_step", args=["home"])).content.decode()
    assert "Invited" in page
    # The practice tag sits outside the card (owner 2026-12-19), with its note there too.
    assert page.index('data-testid="wizard-practice"') < page.index('class="auth-card')
    assert 'data-testid="wizard-practice-note"' in page and 'role="alert"' not in page
    client.post(reverse("owner_setup_step", args=["home"]), {"action": "next"})
    page = client.get(reverse("owner_setup_step", args=["reach"])).content.decode()
    assert "To the address on record" not in page and "12 Practice Lane" in page
    client.post(
        reverse("owner_setup_step", args=["reach"]), {"action": "next", "delivery": "email"}
    )
    client.post(reverse("owner_setup_step", args=["pay"]), {"action": "skip"})
    page = client.get(reverse("owner_setup_step", args=["done"])).content.decode()
    assert "Statements and notices by email" in page
    assert 'data-testid="wizard-practice-end"' in page
    with system_access("t"):
        assert not OwnerSetupProgress.objects.exists()
        assert not ContactProfile.objects.filter(consent_changed_at__isnull=False).exists()
    assert client.post(reverse("owner_setup_try"), {"action": "end"})["Location"] == reverse(
        "rollout"
    )
    assert client.get(reverse("owner_setup_step", args=["home"])).status_code == 403


def test_practice_situations_change_what_the_steps_show(client):
    client.force_login(make_member(board=True))
    client.post(reverse("owner_setup_try"), {"scenario": "bare"})
    page = client.get(reverse("owner_setup_step", args=["reach"])).content.decode()
    assert "To the address on record" in page and "12 Practice Lane" not in page
    client.post(reverse("owner_setup_try"), {"scenario": "coowner"})
    page = client.get(reverse("owner_setup_step", args=["home"])).content.decode()
    assert "c\u2022\u2022\u2022@example.com" in page and 'name="email"' not in page
    client.post(reverse("owner_setup_try"), {"scenario": "covered"})
    page = client.get(reverse("owner_setup_step", args=["pay"])).content.decode()
    assert 'data-testid="household-covered"' in page and "Casey already set up" in page
    client.post(reverse("owner_setup_try"), {"scenario": "email"})
    page = client.get(reverse("owner_setup_step", args=["home"])).content.decode()
    assert 'data-testid="co-owner"' not in page


def test_only_people_who_send_invitations_can_practice(client):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    assert client.get(reverse("owner_setup_try")).status_code == 403
    session = client.session
    session["owner_setup_practice"] = {"s": "email", "done": [], "delivery": "", "helper": ""}
    session.save()
    # A planted practice marker does nothing for an owner: their real steps run.
    page = client.get(reverse("owner_setup_step", args=["home"])).content.decode()
    assert 'data-testid="wizard-practice"' not in page


def test_every_step_can_be_skipped_and_only_times_are_kept(client, owner):
    for step in ("home", "reach", "pay"):
        response = client.post(reverse("owner_setup_step", args=[step]), {"action": "skip"})
        assert response.status_code == 302
    assert response["Location"] == reverse("owner_setup_step", args=["done"])
    page = client.get(response["Location"]).content.decode()
    assert "Almost done" in page and "all set" not in page  # all skipped (owner 2026-12-30)
    row = _row(owner)
    assert row.home_at and row.reach_at and row.pay_at and row.finished_at
    assert not owner_setup.due(owner)
    steps = AuditEvent.objects.filter(action="owner_setup.step").values_list("metadata", flat=True)
    assert {m["step"] for m in steps} == {"home", "reach", "pay", "done"}


@pytest.mark.parametrize(
    ("autopay", "pay_url", "heading"),
    [
        (True, "", "You're all set!"),
        (False, "/pay/", "Almost done"),
        (False, "", "You're all set!"),
    ],
    ids=["paying", "not_paying", "not_offered"],
)
def test_all_set_only_when_nothing_is_left_to_do(client, owner, autopay, pay_url, heading):
    """Owner 2026-12-30: "Don't say you're all set because there's still work to do"."""
    client.post(reverse("owner_setup_step", args=["home"]), {"action": "next"})
    client.post(
        reverse("owner_setup_step", args=["reach"]), {"action": "next", "delivery": "email"}
    )
    client.post(reverse("owner_setup_step", args=["pay"]), {"action": "skip"})
    with (
        mock.patch("community.checklist.autopay_on", return_value=autopay),
        mock.patch("community.checklist.payment_url", return_value=pay_url),
    ):
        page = client.get(reverse("owner_setup_step", args=["done"])).content.decode()
    assert heading in page
    assert ("all set" in page) == (heading != "Almost done")


def test_reach_records_the_notice_choice(client, owner):
    page = client.get(reverse("owner_setup_step", args=["reach"])).content.decode()
    assert "By email" in page and "By mail" in page
    assert "Text me about urgent things" not in page  # texts off
    client.post(reverse("owner_setup_step", args=["reach"]), {"action": "next", "delivery": "post"})
    with system_access("t"):
        profile = ContactProfile.objects.get(person__user=owner)
    assert profile.consent_changed_at is not None and not profile.electronic_notice_consent


def test_urgent_texts_show_only_when_on_and_connected(client, owner, monkeypatch):
    from comms import sms

    monkeypatch.setattr(sms, "available", lambda request=None: True)
    monkeypatch.setattr(sms, "can_send", lambda: False)
    page = client.get(reverse("owner_setup_step", args=["reach"])).content.decode()
    assert "Text me about urgent things" not in page  # on, but no provider
    monkeypatch.setattr(sms, "can_send", lambda: True)
    page = client.get(reverse("owner_setup_step", args=["reach"])).content.decode()
    assert "Text me about urgent things" in page


def test_paying_says_covered_when_the_household_already_pays(client, owner, monkeypatch):
    monkeypatch.setattr(
        owner_setup,
        "household_autopay",
        lambda user, lot: {"who": "Casey Lee", "kind": "bank account", "schedule": "Monthly"},
    )
    page = client.get(reverse("owner_setup_step", args=["pay"])).content.decode()
    assert "Casey Lee already set up" in page and "so you're covered" in page
    assert 'data-testid="wizard-autopay"' not in page  # never a second set-up


def test_paying_never_names_the_supplier(client, owner):
    page = client.get(reverse("owner_setup_step", args=["pay"])).content.decode().lower()
    assert "stripe" not in page


def test_an_unknown_step_is_404(client, owner):
    assert client.get(reverse("owner_setup_step", args=["keys"])).status_code == 404


def test_sign_up_ends_in_the_wizard_for_an_owner(client):
    from accounts.tests.test_passwordless import _accept_passwordless, _invited_owner
    from community.tests.factories import enroll_totp

    _person, token = _invited_owner()
    _accept_passwordless(client, token)
    from accounts.models import User

    enroll_totp(User.objects.get(email="morgan.lee@example.com"))
    response = client.post(reverse("account_setup_done"))
    assert response["Location"] == reverse("owner_setup")


def test_one_reminder_a_week_after_stopping(client, owner):
    client.post(reverse("owner_setup_step", args=["home"]), {"action": "skip"})
    row = _row(owner)
    with system_access("t"):
        OwnerSetupProgress.objects.filter(pk=row.pk).update(
            last_step_at=timezone.now() - datetime.timedelta(days=8)
        )
    mail.outbox = []
    assert owner_setup.remind_stalled() == 1
    assert "Finish setting up" in mail.outbox[-1].subject
    assert reverse("owner_setup") in mail.outbox[-1].body
    assert owner_setup.remind_stalled() == 0  # only one


def test_a_reminder_that_fails_ends_the_run_as_failed_and_goes_out_next_time(
    client, owner, monkeypatch
):
    client.post(reverse("owner_setup_step", args=["home"]), {"action": "skip"})
    with system_access("t"):
        OwnerSetupProgress.objects.filter(pk=_row(owner).pk).update(
            last_step_at=timezone.now() - datetime.timedelta(days=8)
        )
    with monkeypatch.context() as m:
        m.setattr("django.core.mail.message.EmailMessage.send", mock.Mock(side_effect=OSError))
        with pytest.raises(RuntimeError, match="1 setup"):
            owner_setup.remind_stalled()
    assert owner_setup.remind_stalled() == 1


def test_no_reminder_before_a_week_or_once_finished(client, owner):
    client.post(reverse("owner_setup_step", args=["home"]), {"action": "skip"})
    assert owner_setup.remind_stalled() == 0
    with system_access("t"):
        OwnerSetupProgress.objects.filter(person__user=owner).update(
            last_step_at=timezone.now() - datetime.timedelta(days=8),
            finished_at=timezone.now(),
        )
    assert owner_setup.remind_stalled() == 0


def test_the_board_sees_steps_done_never_choices(client, owner):
    client.post(reverse("owner_setup_step", args=["home"]), {"action": "skip"})
    client.post(reverse("owner_setup_step", args=["reach"]), {"action": "next", "delivery": "post"})
    board = make_member(board=True)
    client.force_login(board)
    page = client.get(reverse("rollout")).content.decode()
    assert 'data-testid="owner-setup-table"' in page
    table = page.split('data-testid="owner-setup-table"', 1)[1].split("</table>", 1)[0]
    assert "By mail" not in table and "post" not in table.lower().replace("<td", "")
    assert table.count("Not yet") >= 1


def test_owners_cannot_see_the_board_table(client, owner):
    assert client.get(reverse("rollout")).status_code == 403


@pytest.fixture
def helpers_on():
    from unittest import mock

    from community import assistant
    from core import features
    from core.policy import SYSTEM

    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        features.set_feature(assistant.FEATURE, True, actor=SYSTEM)
        yield


def test_the_helper_step_picks_a_friend_and_all_set_shows_them(client, owner, helpers_on):
    from community import helpers

    page = client.get(reverse("owner_setup_step", args=["home"])).content.decode()
    assert "Step 1 of 4" in page
    page = client.get(reverse("owner_setup_step", args=["helper"])).content.decode()
    assert 'data-testid="wizard-helper-marina"' in page
    assert page.count('id="acorn-nut"') == 1  # the colours once per page
    client.post(
        reverse("owner_setup_step", args=["helper"]), {"action": "next", "helper": "marina"}
    )
    owner.refresh_from_db()
    assert owner.helper == "marina" and owner.helper_asked
    assert not helpers.should_ask(owner)
    page = client.get(reverse("owner_setup_step", args=["done"])).content.decode()
    assert 'data-testid="wizard-done-helper"' in page and "Marina" in page


def test_keeping_the_ticked_default_is_no_pick_of_ones_own(client, owner, helpers_on):
    """#333 SIR-606: the login goes on following the board's choice."""
    from community import helpers

    key = str(helpers.community_default().key)
    client.post(reverse("owner_setup_step", args=["helper"]), {"action": "next", "helper": key})
    owner.refresh_from_db()
    assert owner.helper == "" and owner.helper_asked


def test_skipping_the_helper_keeps_the_community_pick_and_is_not_asked_again(
    client, owner, helpers_on
):
    from community import helpers

    client.post(reverse("owner_setup_step", args=["helper"]), {"action": "skip"})
    owner.refresh_from_db()
    assert owner.helper == "" and owner.helper_asked
    assert not helpers.should_ask(owner)


def test_an_unknown_helper_is_refused(client, owner, helpers_on):
    client.post(
        reverse("owner_setup_step", args=["helper"]), {"action": "next", "helper": "no-such"}
    )
    owner.refresh_from_db()
    assert owner.helper == ""


# --- Review fixes (CodeRabbit, PR 286) ---------------------------------------------------


def test_a_paused_autopay_does_not_cover_the_home(owner, monkeypatch):
    from payments import autopay as auto

    lot = owner_setup.homes(owner)[0]
    monkeypatch.setattr(auto, "for_payer", lambda user, lot: {"status": auto.PAUSED})
    assert owner_setup.household_autopay(owner, lot) is None


def test_no_reminder_for_someone_no_longer_on_a_deed(client, owner, monkeypatch):
    client.post(reverse("owner_setup_step", args=["home"]), {"action": "skip"})
    with system_access("t"):
        OwnerSetupProgress.objects.filter(person__user=owner).update(
            last_step_at=timezone.now() - datetime.timedelta(days=8)
        )
    monkeypatch.setattr(owner_setup, "may_use", lambda user: False)
    mail.outbox = []
    assert owner_setup.remind_stalled() == 0
    assert mail.outbox == []


def test_all_set_does_not_claim_email_when_reach_was_skipped(client, owner):
    for step in ("home", "reach", "pay"):
        client.post(reverse("owner_setup_step", args=[step]), {"action": "skip"})
    page = client.get(reverse("owner_setup_step", args=["done"])).content.decode()
    assert "Statements and notices by email" not in page
    assert "not chosen yet" in page


def test_the_paying_cards_show_the_hoa_costs_when_the_board_shows_them(client, owner, monkeypatch):
    from payments import costs
    from payments import services as pay_services

    monkeypatch.setattr(pay_services, "autopay_on", lambda request=None: True)
    monkeypatch.setattr(
        owner_setup,
        "pay_cards",
        lambda lot: [
            {
                "method": "bank",
                "stripe_method": "us_bank_account",
                "set_up_with": "bank account",
                "total_cents": 4000,
                "fee_cents": 0,
                "hoa_cost_cents": 32,
                "cheapest": True,
            }
        ],
    )
    monkeypatch.setattr(costs, "shown", lambda: False)
    page = client.get(reverse("owner_setup_step", args=["pay"])).content.decode()
    assert 'data-testid="hoa-cost"' not in page
    monkeypatch.setattr(costs, "shown", lambda: True)
    page = client.get(reverse("owner_setup_step", args=["pay"])).content.decode()
    assert 'data-testid="hoa-cost"' in page and "$0.32" in page
    # Under the Set up button (owner 2026-12-30: "keep it small under the Set up button").
    assert page.index(">Set up</button>") < page.index('data-testid="hoa-cost"')
    assert 'name="from_wizard" value="1"' in page


def test_the_wizard_return_is_bound_to_the_home_and_the_set_up_started_from_it(owner):
    import time
    from types import SimpleNamespace

    from community.owner_setup_views import PAY_RETURN_KEY
    from payments import views as pay_views

    lot = owner_setup.homes(owner)[0]
    now = timezone.now()

    def request(marker):
        return SimpleNamespace(user=owner, session={PAY_RETURN_KEY: marker} if marker else {})

    setup = SimpleNamespace(pk=41, lot_id=lot.pk, created_at=now)
    started = int(time.time())
    mine = {"lot": lot.pk, "setup": 41, "at": started}
    # No marker (the page was only visited), an old format, another home.
    assert pay_views._wizard_back(request(None), setup, None) == ""
    assert pay_views._wizard_back(request(started), setup, None) == ""
    assert pay_views._wizard_back(request({**mine, "lot": lot.pk + 999}), setup, None) == ""
    # Another set-up of the same home, even one made at the same moment (catch-up #298).
    overlapping = SimpleNamespace(pk=42, lot_id=lot.pk, created_at=now)
    assert pay_views._wizard_back(request(mine), overlapping, None) == ""
    # A marker from before the set-up id was kept.
    assert pay_views._wizard_back(request({"lot": lot.pk, "at": started}), setup, None) == ""
    back = pay_views._wizard_back(request(mine), setup, None)
    assert back == reverse("owner_setup_step", args=["pay"])


def test_confirming_the_text_code_returns_to_the_step_to_save_the_choice(
    client, owner, monkeypatch
):
    from comms import sms

    asked = {}
    monkeypatch.setattr(sms, "confirm", lambda **kw: asked.update(kw) or "+12155550123")
    response = client.post(
        reverse("owner_setup_step", args=["reach"]), {"action": "verify_text", "code": "123456"}
    )
    assert asked["urgent"] is True  # what the button says (SIR-001)
    assert response["Location"] == reverse("owner_setup_step", args=["reach"])
    assert _row(owner).reach_at is None  # Continue saves the choice and moves on


def test_a_practice_form_sent_after_the_practice_ended_saves_nothing_real(client):
    """Catch-up #331 (CodeRabbit on 0.146): a step opened in a practice run and
    sent from another tab after the practice ended never goes down the real
    steps (it would save the board member's own notice choice)."""
    import re

    me = make_member(board=True, lots=[LotFactory()])
    client.force_login(me)
    client.post(reverse("owner_setup_try"), {"scenario": "email"})
    page = client.get(reverse("owner_setup_step", args=["reach"])).content.decode()
    run = re.search(r'name="practice_run" value="([0-9a-f]{16})"', page).group(1)
    client.post(reverse("owner_setup_try"), {"action": "end"})
    response = client.post(
        reverse("owner_setup_step", args=["reach"]),
        {"action": "next", "delivery": "post", "practice_run": run},
    )
    assert response["Location"] == reverse("owner_setup_step", args=["reach"])
    with system_access("t"):
        assert not OwnerSetupProgress.objects.filter(reach_at__isnull=False).exists()
        assert not ContactProfile.objects.filter(consent_changed_at__isnull=False).exists()
    # The real steps' own form (no practice run) still works.
    page = client.get(reverse("owner_setup_step", args=["reach"])).content.decode()
    assert 'name="practice_run" value=""' in page
    client.post(
        reverse("owner_setup_step", args=["reach"]),
        {"action": "next", "delivery": "email", "practice_run": ""},
    )
    assert _row(me).reach_at is not None


def test_a_real_step_form_sent_during_a_later_practice_is_not_taken_as_practice(client):
    me = make_member(board=True, lots=[LotFactory()])
    client.force_login(me)
    client.post(reverse("owner_setup_try"), {"scenario": "bare"})
    client.post(
        reverse("owner_setup_step", args=["reach"]),
        {"action": "next", "delivery": "post", "practice_run": ""},
    )
    page = client.get(reverse("owner_setup_step", args=["done"])).content.decode()
    assert "Statements and notices by mail" not in page


def test_a_practice_run_offers_texts_as_a_new_owner_would_see_them(rf, monkeypatch):
    """Catch-up #331: the practice shows a new owner's step, so the board
    member's own text-message permission doesn't decide it."""
    from comms import sms
    from core import policy

    monkeypatch.setattr(sms, "available", lambda request=None: True)
    monkeypatch.setattr(sms, "can_send", lambda: True)
    monkeypatch.setattr(policy, "can", lambda user, perm, *a, **k: False)
    request = rf.get("/")
    request.user = make_member(board=True)
    assert owner_setup.texts_offered(request, practice=True) is True
    assert owner_setup.texts_offered(request) is False
    monkeypatch.setattr(sms, "can_send", lambda: False)
    assert owner_setup.texts_offered(request, practice=True) is False


def test_an_owner_who_finishes_while_the_reminders_go_gets_none(client, owner, monkeypatch):
    """D-STILL-NEEDED."""
    client.post(reverse("owner_setup_step", args=["home"]), {"action": "skip"})
    row = _row(owner)
    with system_access("t"):
        OwnerSetupProgress.objects.filter(pk=row.pk).update(
            last_step_at=timezone.now() - datetime.timedelta(days=8)
        )

    def finishes(user):
        with system_access("t"):
            OwnerSetupProgress.objects.filter(pk=row.pk).update(finished_at=timezone.now())
        return True

    assert owner_setup.reminder_needed([row.pk])
    monkeypatch.setattr(owner_setup, "may_use", finishes)
    mail.outbox = []
    assert owner_setup.remind_stalled() == 0 and not mail.outbox
    assert not owner_setup.reminder_needed([row.pk])


def _practice_paying(client, monkeypatch, scenario="email"):
    from payments import services as pay_services

    monkeypatch.setattr(pay_services, "autopay_on", lambda request=None: True)
    client.force_login(make_member(board=True))
    client.post(reverse("owner_setup_try"), {"scenario": scenario})
    return reverse("owner_setup_step", args=["pay"])


def test_a_practice_set_up_shows_where_the_payment_page_opens(client, monkeypatch):
    """Owner 2026-12-30: "doesn't seem to take me to the actual Stripe portal, it just let
    me pick an option and continue on". Practice says so on a page of its own, then goes on
    to the next step as the real return does; no set-up is ever started."""
    from payments import autopay as auto
    from payments.models import AutopaySetup

    monkeypatch.setattr(
        auto, "start_setup_with_id", mock.Mock(side_effect=AssertionError("started for real"))
    )
    pay = _practice_paying(client, monkeypatch)
    opened = client.post(pay, {"action": "next", "method": "us_bank_account"})
    page = client.get(opened["Location"]).content.decode()
    assert 'data-testid="practice-payment"' in page and "bank account details" in page
    assert 'data-testid="wizard-practice"' in page and "stripe" not in page.lower()
    gone_on = client.post(pay, {"action": "paid", "method": "us_bank_account"})
    assert gone_on["Location"] == reverse("owner_setup_step", args=["done"])
    page = client.get(gone_on["Location"]).content.decode()
    assert "not set up yet" not in page
    # Back on the step, the home is covered: never a second set-up.
    page = client.get(pay).content.decode()
    assert 'data-testid="household-covered"' in page
    with system_access("t"):
        assert not AutopaySetup.objects.unscoped("t").exists()
        assert not OwnerSetupProgress.objects.exists()


@pytest.mark.parametrize("action", ["skip", "next"])
def test_a_practice_without_a_set_up_never_says_paying_is_done(client, monkeypatch, action):
    pay = _practice_paying(client, monkeypatch)
    response = client.post(pay, {"action": action})
    stays = action == "next"  # nothing picked
    assert (response["Location"] == pay) is stays
    page = client.get(reverse("owner_setup_step", args=["done"])).content.decode()
    assert "not set up yet" in page


def test_a_practice_ends_as_real_use_does_without_automatic_payments(client, monkeypatch):
    """0.238.0 review (SIR-002): practice said "Almost done", a real owner "You're all set!"."""
    from payments import services as pay_services

    pay = _practice_paying(client, monkeypatch)
    monkeypatch.setattr(pay_services, "autopay_on", lambda request=None: False)
    client.post(reverse("owner_setup_step", args=["home"]), {"action": "next"})
    client.post(
        reverse("owner_setup_step", args=["reach"]), {"action": "next", "delivery": "email"}
    )
    client.post(pay, {"action": "next"})
    page = client.get(reverse("owner_setup_step", args=["done"])).content.decode()
    assert "You're all set!" in page and "not set up yet" not in page


def test_the_practice_payment_page_is_for_practice_runs_only(client, owner, monkeypatch):
    """The real steps ignore its address and its answer; an unknown method opens nothing."""
    pay = reverse("owner_setup_step", args=["pay"])
    page = client.get(pay + "?paying=card").content.decode()
    assert 'data-testid="practice-payment"' not in page
    client.post(pay, {"action": "paid", "method": "card"})
    assert _row(owner).pay_at is None
    pay = _practice_paying(client, monkeypatch)
    assert client.post(pay, {"action": "next", "method": "cash"})["Location"] == pay
    page = client.get(pay + "?paying=cash").content.decode()
    assert 'data-testid="practice-payment"' not in page
