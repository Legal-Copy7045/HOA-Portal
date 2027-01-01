"""D-TEXT-CHOICES (owner 2026-12-22): each owner switches each kind of text on
or off; dues reminders and payment texts go only to those who chose them, once,
in the daytime, without an amount or the payment service's name."""

# ruff: noqa: F811 - pytest fixtures imported by name

import datetime
from unittest import mock

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import sms, texts
from comms.models import SmsVerification, TextMessage, TextState, UrgentNotice
from comms.tests.test_sms import (  # noqa: F401 - fixtures
    FakeProvider,
    _opt_in,
    _profile,
    fake,
    sms_on,
    w,
)
from community import services as community
from community import terms
from community.models import Ownership
from community.tests.factories import make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import services as ledger

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
D = datetime.date
# Three days before a monthly payment due on the 1st: the first reminder day.
FIXED_DAY = datetime.date(2026, 6, 28)
NUMBER, OTHER = "215-555-0123", "215-555-0188"


def _at(hour, day=FIXED_DAY):
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time(hour)))


def _choose(user, number, fake, **on):
    _opt_in(user, number, fake)
    community.set_text_choices(user=user, choices={"urgent": False, **on})
    fake.sent.clear()


def _rows(**kw):
    return TextMessage.objects.unscoped("t").filter(**kw)


def _rule(key, value):
    community.set_rule(key=key, value=value, citation="Board resolution (test)", actor=SYSTEM)


@pytest.fixture
def dues():
    _rule("dues.monthly_cents", "4500")


# --- The switches ------------------------------------------------------------------------


def test_confirming_a_number_turns_on_urgent_notices_and_nothing_else(w, fake, sms_on):
    _opt_in(w["owner"], NUMBER, fake)
    assert community.text_choices(w["owner"]) == {"urgent": True, "dues": False, "payments": False}


def test_each_switch_is_saved_on_its_own_and_audited(client, w, fake, sms_on):
    _opt_in(w["owner"], NUMBER, fake)
    client.force_login(w["owner"])
    response = client.post(reverse("sms_choices"), {"dues": "on"})
    assert response["Location"].endswith("#text-choices")
    assert community.text_choices(w["owner"]) == {"urgent": False, "dues": True, "payments": False}
    event = AuditEvent.objects.get(action="sms.choices_changed")
    assert event.metadata == {
        "urgent": False,
        "dues": True,
        "payments": False,
        "version": community.TEXT_CHOICES_VERSION,
    }
    # The same answer again changes and records nothing.
    client.post(reverse("sms_choices"), {"dues": "on"})
    assert AuditEvent.objects.filter(action="sms.choices_changed").count() == 1
    assert community.sms_recipients() == []  # urgent notices are off


def test_all_off_keeps_the_number_so_it_is_easy_to_turn_back_on(client, w, fake, sms_on):
    _opt_in(w["owner"], NUMBER, fake)
    client.force_login(w["owner"])
    client.post(reverse("sms_choices"), {})
    profile = _profile(w["owner"])
    assert profile.sms_number == "+12155550123" and not profile.wants_texts
    page = client.get(reverse("my_profile")).content.decode()
    assert "Stop all texts and remove my number" in page and 'id="text-dues"' in page


def test_the_page_shows_the_switches_in_their_own_card(client, w, fake, sms_on):
    client.force_login(w["owner"])
    page = client.get(reverse("my_profile")).content.decode()
    card = page[page.index('data-testid="text-choices"') :]
    assert "<h2>Text messages</h2>" in card and "Add my cell number" in card
    assert 'id="text-dues"' not in card  # no number yet: nothing to switch on
    _opt_in(w["owner"], NUMBER, fake)
    page = client.get(reverse("my_profile")).content.decode()
    for kind, _label, _help in texts.SWITCHES:
        assert f'id="text-{kind}"' in page
    row = page[page.index('id="text-dues" ') :]
    assert "checked" not in row[: row.index(">")]
    for words in ("Message and data rates may apply", "Reply STOP", "HELP", "Always sent"):
        assert words in page


def test_no_switches_while_texts_are_off(client, w):
    client.force_login(w["owner"])
    page = client.get(reverse("my_profile")).content.decode()
    assert "<h2>Email updates</h2>" in page and "text-choices" not in page


def test_choices_need_a_confirmed_number(w, sms_on):
    with pytest.raises(community.CommunityError):
        community.set_text_choices(user=w["owner"], choices={"dues": True})
    assert _profile(w["owner"]) is None or not _profile(w["owner"]).sms_dues


def test_only_your_own_choices_and_only_with_a_home_or_role(client, w, fake, sms_on):
    _opt_in(w["owner"], NUMBER, fake)
    _opt_in(w["other"], OTHER, fake)
    client.force_login(w["other"])
    client.post(reverse("sms_choices"), {"payments": "on"})
    assert community.text_choices(w["owner"]) == {"urgent": True, "dues": False, "payments": False}
    with pytest.raises(PermissionDenied):
        community.set_text_choices(user=make_member(), choices={"dues": True})
    client.logout()
    assert client.post(reverse("sms_choices"))["Location"].startswith(reverse("account_login"))


def test_a_former_owner_cannot_change_them_and_gets_no_reminder(w, fake, sms_on, dues):
    _choose(w["owner"], NUMBER, fake, dues=True)
    with system_access("t"):
        ownership = Ownership.objects.get(person__user=w["owner"])
    community.end_ownership(ownership, actor=SYSTEM)
    with pytest.raises(PermissionDenied):
        community.set_text_choices(user=w["owner"], choices={"dues": True})
    assert texts.queue_dues_reminders(FIXED_DAY) == 0


def test_a_changed_number_keeps_the_switches(w, fake, sms_on):
    _choose(w["owner"], NUMBER, fake, dues=True)
    _opt_in(w["owner"], OTHER, fake)
    assert community.text_choices(w["owner"]) == {"urgent": False, "dues": True, "payments": False}


def test_a_changed_number_is_audited_as_that(client, w, fake, sms_on):
    _choose(w["owner"], NUMBER, fake, payments=True)
    client.force_login(w["owner"])
    sms.start_verification(user=w["owner"], number=OTHER)
    answer = client.post(
        reverse("sms_verify"), {"code": fake.code_for("+12155550188")}, follow=True
    )
    page = answer.content.decode()
    assert "The texts you turned on will go to your number" in page
    assert "Urgent texts will go" not in page
    assert AuditEvent.objects.filter(action="sms.number_changed").count() == 1
    assert AuditEvent.objects.filter(action="sms.opted_in").count() == 1  # the first number


def test_a_changed_number_with_every_switch_off_says_to_choose(client, w, fake, sms_on):
    _choose(w["owner"], NUMBER, fake)
    client.force_login(w["owner"])
    sms.start_verification(user=w["owner"], number=OTHER)
    page = client.post(reverse("sms_verify"), {"code": fake.code_for("+12155550188")}, follow=True)
    assert "is confirmed. Choose which texts you get." in page.content.decode()


def test_asking_for_urgent_texts_turns_them_on_for_a_number_on_file(w, fake, sms_on):
    """SIR-001: the owner setup button says Turn on urgent texts."""
    _choose(w["owner"], NUMBER, fake, dues=True)
    sms.start_verification(user=w["owner"], number=NUMBER)
    sms.confirm(user=w["owner"], code=fake.code_for("+12155550123"), urgent=True)
    assert community.text_choices(w["owner"]) == {"urgent": True, "dues": True, "payments": False}
    assert AuditEvent.objects.filter(action="sms.opted_in").count() == 2


def test_a_phone_that_replied_stop_is_told_to_text_start(w, sms_on, monkeypatch):
    class Refuses:
        name, available = "fake", True

        def send(self, to, body):
            return sms.SendResult(ok=False, opted_out=True)

    monkeypatch.setattr(sms, "provider", lambda: Refuses())
    with pytest.raises(sms.SmsError, match="Text START to our number"):
        sms.start_verification(user=w["owner"], number=NUMBER)


def test_old_codes_and_the_numbers_typed_go_after_a_day(w, fake, sms_on):
    now = timezone.now()
    for number in (NUMBER, OTHER):
        sms.start_verification(user=w["owner"], number=number)
    rows = SmsVerification.objects.unscoped("t")
    rows.filter(number="+12155550123").update(created_at=now - datetime.timedelta(hours=25))
    assert sms.forget_old_codes(now) == 1
    assert [r.number for r in SmsVerification.objects.unscoped("t")] == ["+12155550188"]


def test_removing_the_number_turns_everything_off(w, fake, sms_on):
    _choose(w["owner"], NUMBER, fake, dues=True, payments=True)
    sms.stop(user=w["owner"])
    profile = _profile(w["owner"])
    assert profile.sms_number == "" and not (profile.sms_dues or profile.sms_payments)


def test_security_texts_reach_a_person_with_any_switch_on(w, fake, sms_on):
    _choose(w["owner"], NUMBER, fake, payments=True)
    assert community.recovery_contacts(w["owner"])[1] == "+12155550123"
    community.set_text_choices(user=w["owner"], choices={})
    assert community.recovery_contacts(w["owner"])[1] == ""


# --- Dues reminders ----------------------------------------------------------------------


def test_a_dues_reminder_goes_once_to_those_who_chose_it(w, fake, sms_on, dues):
    _choose(w["owner"], NUMBER, fake, dues=True)
    _choose(w["other"], OTHER, fake, payments=True)
    assert texts.queue_dues_reminders(FIXED_DAY - datetime.timedelta(days=1)) == 0  # too early
    assert texts.queue_dues_reminders(FIXED_DAY) == 1
    assert texts.queue_dues_reminders(FIXED_DAY) == 0
    assert texts.send_queued(_at(10))["sent"] == 1
    assert texts.send_queued(_at(11))["sent"] == 0
    ((number, body),) = fake.sent
    assert number == "+12155550123"
    assert "due July 1" in body and "/my-account/" in body and body.endswith(sms.STOP_NOTE)
    assert "$" not in body and "Alpha" not in body
    # The reminder still goes the day before if the first day was missed.
    assert texts.next_due_on(D(2026, 6, 30)) == D(2026, 7, 1)
    assert AuditEvent.objects.get(action="sms.dues_queued").metadata == {
        "period": "2026-07",
        "count": 1,
    }


@pytest.mark.parametrize("why", ["credit", "autopay", "attorney", "first_charge", "off"])
def test_no_reminder_when_there_is_nothing_to_do(w, fake, sms_on, dues, why, monkeypatch):
    _choose(w["owner"], NUMBER, fake, dues=True)
    if why == "credit":
        ledger.record_payment(
            lot=w["lot"], amount_cents=9000, received_on=FIXED_DAY, method="check", actor=SYSTEM
        )
    elif why == "autopay":
        from payments import autopay

        monkeypatch.setattr(autopay, "autopay_enabled", lambda request=None: True)
        monkeypatch.setattr(autopay, "state", lambda account_id: autopay.State(autopay.ON))
    elif why == "attorney":
        monkeypatch.setattr("ledger.carried_stage.with_attorney", lambda *a, **k: True)
    elif why == "first_charge":
        _rule("golive.first_charge_on", "2026-07-01")
    else:
        _rule("texts.dues_reminder_days", "0")
    assert texts.queue_dues_reminders(FIXED_DAY) == 0


def test_a_paused_portal_wide_autopay_still_reminds(w, fake, sms_on, dues, monkeypatch):
    from payments import autopay

    _choose(w["owner"], NUMBER, fake, dues=True)
    monkeypatch.setattr(autopay, "autopay_enabled", lambda request=None: True)
    monkeypatch.setattr(autopay, "state", lambda account_id: autopay.State(autopay.ON))
    monkeypatch.setattr("payments.autopay_pause.paused", lambda: True)
    assert texts.queue_dues_reminders(FIXED_DAY) == 1


def test_paid_before_the_text_goes_means_no_text(w, fake, sms_on, dues):
    _choose(w["owner"], NUMBER, fake, dues=True)
    texts.queue_dues_reminders(FIXED_DAY)
    ledger.record_payment(
        lot=w["lot"], amount_cents=4500, received_on=FIXED_DAY, method="check", actor=SYSTEM
    )
    assert texts.send_queued(_at(10)) == {"sent": 0, "failed": 0, "skipped": 1}
    assert fake.sent == []


def test_a_charge_posted_ahead_and_still_open_is_reminded(w, fake, sms_on, dues):
    _choose(w["owner"], NUMBER, fake, dues=True)
    ledger.post_monthly_assessments(year=2026, month=7, actor=w["board"])
    assert texts.queue_dues_reminders(FIXED_DAY) == 1


@pytest.mark.parametrize("posted", [True, False])
@pytest.mark.parametrize("cents,reminded", [(4500, 0), (2000, 1)])
def test_a_bank_payment_on_its_way_counts_as_paid(
    w, fake, sms_on, dues, monkeypatch, posted, cents, reminded
):
    """SIR-003: never urge someone to pay twice."""
    _choose(w["owner"], NUMBER, fake, dues=True)
    if posted:
        ledger.post_monthly_assessments(year=2026, month=7, actor=w["board"])
    monkeypatch.setattr("payments.bank_status.one_time_processing", lambda lot_id: [(cents, [])])
    assert texts.queue_dues_reminders(FIXED_DAY) == reminded


# --- Payment texts -----------------------------------------------------------------------


def _event(user, key="payment:1:received", about="payment_received"):
    return texts.payment_event(about, user_ids=[user.pk], key=key)


def test_a_payment_text_only_if_chosen_and_never_twice(w, fake, sms_on):
    _choose(w["owner"], NUMBER, fake, payments=True)
    _choose(w["other"], OTHER, fake, dues=True)
    assert _event(w["owner"]) == 1
    assert _event(w["owner"]) == 0
    assert _event(w["other"]) == 0
    assert texts.send_queued(_at(12))["sent"] == 1
    assert len(fake.sent) == 1 and "we received your payment" in fake.sent[0][1]


@pytest.mark.parametrize("about", sorted(texts.WORDS))
def test_no_text_names_the_supplier_an_amount_or_runs_long(about):
    body = texts.compose(about, due=D(2026, 9, 28))
    assert "stripe" not in body.lower() and "$" not in body
    assert body.isascii()  # one odd character halves what fits in a text
    assert len(body) <= 306  # two segments at most
    assert body.endswith(sms.STOP_NOTE)


def test_the_reminder_and_its_switch_use_the_communitys_word(settings):
    """Owner 2026-12-22: "we should use whatever the configuration has"."""
    due, kinds = D(2027, 4, 1), community.TEXT_CHOICES
    assert "your monthly assessment payment is due April 1." in texts.compose("dues_due", due=due)
    assert "Assessment reminders" in [s["label"] for s in texts.switches({}, kinds)]
    with mock.patch("community.terms.charge_term", return_value=terms.parse("Dues")):
        assert "your monthly dues payment is due April 1." in texts.compose("dues_due", due=due)
        assert "Dues reminders" in [s["label"] for s in texts.switches({}, kinds)]


@pytest.mark.parametrize("hour,sent", [(8, 0), (9, 1), (19, 1), (20, 0), (23, 0)])
def test_nothing_goes_at_night(w, fake, sms_on, hour, sent):
    _choose(w["owner"], NUMBER, fake, payments=True)
    _event(w["owner"])
    _rows().update(expires_at=_at(23) + datetime.timedelta(days=1))
    assert texts.send_queued(_at(hour))["sent"] == sent
    assert _rows(state=TextState.QUEUED).count() == 1 - sent


def test_an_out_of_date_text_is_dropped(w, fake, sms_on):
    _choose(w["owner"], NUMBER, fake, payments=True)
    _event(w["owner"])
    late = timezone.now() + texts.PAYMENT_LIFE + datetime.timedelta(hours=1)
    assert texts.send_queued(late)["skipped"] == 1 and fake.sent == []


def test_a_switch_turned_off_while_waiting_stops_the_text(w, fake, sms_on):
    _choose(w["owner"], NUMBER, fake, payments=True)
    _event(w["owner"])
    community.set_text_choices(user=w["owner"], choices={"dues": True})
    assert texts.send_queued(_at(12)) == {"sent": 0, "failed": 0, "skipped": 1}


def test_a_stop_reply_turns_every_switch_off(w, sms_on):
    provider = FakeProvider()
    with mock.patch("comms.sms.provider", return_value=provider):
        _choose(w["owner"], NUMBER, provider, dues=True, payments=True)
        _event(w["owner"])
        provider.opted_out = {"+12155550123"}
        assert texts.send_queued(_at(12))["failed"] == 1
    assert community.text_choices(w["owner"]) is None
    assert not _profile(w["owner"]).sms_dues


def test_a_text_a_stopped_worker_was_sending_is_never_sent_again(w, fake, sms_on):
    _choose(w["owner"], NUMBER, fake, payments=True)
    _event(w["owner"])
    _rows().update(state=TextState.SENDING, started_at=_at(9))
    texts.send_queued(_at(12))
    assert fake.sent == [] and _rows().get().state == TextState.FAILED


def test_the_message_hold_drops_them(w, fake, sms_on, monkeypatch):
    from comms import mailhold
    from comms.models import HeldMessage

    _choose(w["owner"], NUMBER, fake, payments=True)
    _event(w["owner"])
    monkeypatch.setattr(mailhold, "active", lambda: True)
    assert texts.send_queued(_at(12))["skipped"] == 1
    assert fake.sent == [] and HeldMessage.objects.filter(channel="text").count() == 1


def test_a_text_problem_never_touches_the_payment(w, fake, sms_on, monkeypatch):
    monkeypatch.setattr(texts, "_queue", mock.Mock(side_effect=RuntimeError("no")))
    assert _event(w["owner"]) == 0


def test_a_row_holds_no_number_and_nobody_reads_anothers(w, fake, sms_on):
    _choose(w["owner"], NUMBER, fake, payments=True)
    _event(w["owner"])
    row = _rows().values().get()
    digits = NUMBER.replace("-", "")[-7:]  # not "555", which a time of day can hold
    assert not any(x in str(v) for v in row.values() for x in (digits, NUMBER))
    assert TextMessage.objects.for_user(w["other"]).count() == 0
    assert TextMessage.objects.for_user(w["board"]).count() == 0


# --- The board's page --------------------------------------------------------------------


def test_the_board_sees_counts_only(client, w, fake, sms_on):
    _choose(w["owner"], NUMBER, fake, dues=True, payments=True)
    _event(w["owner"])
    texts.send_queued(_at(12))
    _rows().update(finished_at=timezone.now())
    UrgentNotice.objects.create(
        message="Water off", link_path="/", sent_by=w["board"], sent_count=3
    )
    sent = texts.sent_this_month()
    codes = AuditEvent.objects.filter(action="sms.code_sent").count()
    assert codes == 1
    assert sent == {
        "urgent": 3,
        "dues": 0,
        "payments": 1,
        "codes": codes,
        "helper": 0,
        "total": 4 + codes,
    }
    assert community.text_choice_counts() == {"urgent": 0, "dues": 1, "payments": 1}
    client.force_login(w["board"])
    page = client.get(reverse("urgent_notice")).content.decode()
    assert "Texts this month:" in page and "on for 1<" in page
    assert "0123" not in page


def test_the_board_is_told_when_a_text_would_wake_people(client, w, fake, sms_on):
    client.force_login(w["board"])
    for day, shown in ((True, False), (False, True)):
        with mock.patch("comms.texts.daytime", return_value=day):
            page = client.get(reverse("urgent_notice")).content.decode()
        assert ('data-testid="night-note"' in page) is shown


# --- Release 0.162.0 review ---------------------------------------------------------------


@pytest.mark.parametrize(
    "case,reminded",
    [("declined", 1), ("expired", 1), ("", 0), ("approved", 0), ("lapsed", 0), ("new_month", 0)],
)
def test_a_yearly_payment_the_board_did_not_approve_is_reminded(
    w, fake, sms_on, dues, monkeypatch, case, reminded
):
    """BUG-001, SIR-508, SIR-509: automatic payments read as on, but nobody pays those months.
    An approval never charged in time leaves them to the monthly charges (0.166)."""
    from ledger.accounts import current_account_id
    from payments import autopay
    from payments.models import AutopayReview, AutopayReviewDecision

    _choose(w["owner"], NUMBER, fake, dues=True)
    monkeypatch.setattr(autopay, "autopay_enabled", lambda request=None: True)
    month = 7 if case == "new_month" else 6
    on = autopay.State(autopay.ON, schedule=autopay.ANNUAL, annual_month=month)
    outcome = {"lapsed": "approved", "new_month": "declined"}.get(case, case)
    if case == "lapsed":  # approved too long ago to be charged any more
        monkeypatch.setattr("payments.autopay_review.APPROVED_CHARGE_DAYS", -1)
    monkeypatch.setattr(autopay, "state", lambda account_id: on)
    monkeypatch.setattr(autopay, "_still_owns", lambda st, row: True)
    with system_access("t"):
        review = AutopayReview.objects.create(
            lot=w["lot"],
            account_id=current_account_id(w["lot"].pk),
            schedule=autopay.ANNUAL,
            period="2025" if case == "new_month" else "2026",
            covers_from="2025-10" if case == "new_month" else "2026-06",
            covers_through="2026-09" if case == "new_month" else "2027-05",
            method="card",
            base_cents=1,
            surcharge_cents=0,
            total_cents=1,
            limit_cents=0,
            expires_at=timezone.now() + datetime.timedelta(days=9),
        )
        if outcome:
            AutopayReviewDecision.objects.create(review=review, outcome=outcome, reason="t")
        assert autopay.covered_by_annual(review.account_id, "2026-07", on) is (case != "lapsed")
    assert texts.queue_dues_reminders(FIXED_DAY) == reminded


@pytest.mark.parametrize("leaves,reminded", [(D(2026, 7, 1), 0), (D(2026, 7, 2), 1)])
def test_a_seller_is_not_reminded_of_what_the_buyers_will_owe(
    w, fake, sms_on, dues, leaves, reminded
):
    """SIR-504: a sale recorded ahead."""
    _choose(w["owner"], NUMBER, fake, dues=True)
    texts.queue_dues_reminders(FIXED_DAY)  # queued before the sale was recorded
    with system_access("t"):
        Ownership.objects.filter(person__user=w["owner"]).update(end_date=leaves)
    assert texts.send_queued(_at(10))["sent"] == reminded
    _rows().delete()
    assert texts.queue_dues_reminders(FIXED_DAY) == reminded


def test_the_reminder_days_have_a_limit():
    """SIR-503: a month or more ahead would be the wrong month's payment."""
    with pytest.raises(community.CommunityError, match="28"):
        _rule("texts.dues_reminder_days", "29")


def test_a_stop_reply_found_while_sending_is_audited(w, sms_on):
    """SIR-506."""
    provider = FakeProvider()
    with mock.patch("comms.sms.provider", return_value=provider):
        _choose(w["owner"], NUMBER, provider, payments=True)
        _event(w["owner"])
        provider.opted_out = {"+12155550123"}
        texts.send_queued(_at(10))
    event = AuditEvent.objects.get(action="sms.opted_out")
    assert event.metadata == {"by": "phone company"}


def test_a_new_number_waiting_says_where_texts_go_with_urgent_off(client, w, fake, sms_on):
    """SIR-507."""
    _choose(w["owner"], NUMBER, fake, dues=True)
    sms.start_verification(user=w["owner"], number=OTHER)
    client.force_login(w["owner"])
    assert "texts keep going to your number" in client.get(reverse("my_profile")).content.decode()
