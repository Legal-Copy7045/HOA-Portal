"""D-SMS-HELPER (owner 2026-12-31): text the portal's number and the helper the person picked
answers. No network: Twilio's message list and the AI are faked."""

# ruff: noqa: F811 - pytest fixtures imported by name

import datetime
import io
import json
from datetime import timedelta
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from comms import sms, sms_helper, texts, threads
from comms.models import (
    Announcement,
    HelperText,
    HelperTextState,
    HelperTextWhy,
    Tester,
    TextMessage,
)
from comms.tests.test_sms import FakeProvider, _opt_in, _profile, fake, w  # noqa: F401
from community import assistant, assistant_mine
from community import services as community
from core import ai, features, rate_limit
from core.models import Heartbeat
from core.policy import SYSTEM
from core.scoping import system_access
from operations.models import OwnerRequest

pytestmark = pytest.mark.django_db
NUMBER = "+12155550123"
STRANGER = "+12155550999"
_REAL_PROVIDER = sms.provider


@pytest.fixture
def on(w, fake):
    for key in ("sms", "help_assistant", "sms_helper"):
        features.set_feature(key, True, actor=SYSTEM, _agreed=True)
    _opt_in(w["owner"], NUMBER, fake)
    User.objects.filter(pk=w["owner"].pk).update(helper="rusty")
    fake.sent.clear()
    Heartbeat.objects.create(name=sms_helper.BEAT, at=timezone.now() - timedelta(days=1))
    with (
        mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"),
        mock.patch("core.ai_usage.usable", return_value=True),
    ):
        yield w


class Texts:
    def __init__(self):
        self.waiting, self.n = [], 0

    def add(self, body, sender=NUMBER, at=None):
        self.n += 1
        at = at or timezone.now()
        self.waiting.append(sms.Incoming(f"SM{self.n:032d}", sender, body, at))


@pytest.fixture
def phone():
    box = Texts()

    def read(since):
        return [t for t in reversed(box.waiting) if t.at >= since]

    with mock.patch("comms.sms.read_incoming", side_effect=read):
        yield box


def _answer(**kw):
    return mock.patch("community.assistant.ask", return_value=assistant.Answer(**kw))


def _answer_ai(intent):
    result = {"found": False, "intent": intent}
    return mock.patch("core.ai.answer_question", return_value=result)


def _said(fake) -> str:
    assert len(fake.sent) == 1, fake.sent
    return fake.sent[0][1]


def _requests():
    with system_access("t"):
        return list(OwnerRequest.objects.all())


# --- Answers ------------------------------------------------------------------------------


def test_a_question_is_answered_once_under_the_helper_the_person_picked(on, fake, phone):
    phone.add("Can I put up a fence?")
    quote = assistant.Quote("Declaration, Section 7.2", "x", "/documents/1/")
    with _answer(outcome="answered", summary="Fences need approval first.", quotes=[quote]) as ask:
        sms_helper.poll()
        sms_helper.poll()
    ask.assert_called_once_with("Can I put up a fence?", actor=on["owner"], by_text=True)
    to, body = fake.sent[0]
    assert to == NUMBER and len(fake.sent) == 1
    assert body.startswith("Rusty: Fences need approval first. (Source: Declaration, Section 7.2)")
    assert "/documents/1/" in body and "can be wrong" in body and body.endswith(sms.STOP_NOTE)
    assert not _requests()


def test_only_the_first_answer_says_it_can_be_wrong(on, fake, phone):
    with _answer(outcome="answered", summary="Yes."):
        phone.add("One question?")
        sms_helper.poll()
        phone.add("Another question?")
        sms_helper.poll()
    assert "can be wrong" in fake.sent[0][1] and "can be wrong" not in fake.sent[1][1]


@pytest.mark.parametrize("intent", [i for i in assistant_mine.INTENTS if i != "none"])
def test_only_the_listed_kinds_are_written_out(on, intent):
    mine = assistant_mine.Mine(
        intent, "Heading", [assistant_mine.Line("You owe $123.45")], ("Open", "/my-account/")
    )
    words = sms_helper.words_for(assistant.Answer("mine", mine=mine))
    links = {"statement", "payment_method", "other_mine", *assistant_mine.BOARD_INTENTS}
    assert ("$123.45" in words) == (intent not in links)
    assert ("/my-account/" in words) == (intent in links - {"home"})  # information, not links
    both = assistant.Answer("answered", summary="Dues are monthly.", mine=mine)
    assert ("$123.45" in sms_helper.words_for(both)) == (intent not in links)


def _charge(lot, cents):
    from ledger import services as ledger

    ledger.post_charge(
        lot=lot,
        kind="other_charge",
        amount_cents=cents,
        description="Test charge",
        posted_on=timezone.localdate(),
        actor=SYSTEM,
    )


def test_a_balance_question_gets_the_persons_own_balance(on, fake, phone):
    """Owner 2027-01-02: "it's just a number"."""
    _charge(on["lot"], 12345)
    phone.add("Hello, what is my balance?")
    sms_helper.poll()
    body = _said(fake)
    assert "Rusty: Your home, 1 Alpha Way: you owe $123.45" in body and "http" not in body
    assert not _requests()


def _ask(phone, fake, question, sender=NUMBER, intent="none") -> str:
    fake.sent.clear()
    phone.add(question, sender=sender)
    with _answer_ai(intent):
        sms_helper.poll()
    return _said(fake)


def test_each_home_of_several_is_named(on, fake, phone):
    from community.tests.factories import LotFactory, days_ago

    second = LotFactory()
    community.record_ownership(
        person=on["owner"].person, lot=second, start_date=days_ago(100), actor=SYSTEM
    )
    _charge(on["lot"], 1_234_567)
    _charge(second, 500)
    body = _ask(phone, fake, "What do I owe?")
    assert f"{on['lot'].street_address}: you owe $12,345.67" in body
    assert f"{second.street_address}: you owe $5.00" in body


def test_the_last_payment_is_its_date_and_amount_only(on, fake, phone):
    from ledger import services as ledger

    today = timezone.localdate()
    for days, cents in ((40, 1100), (3, 2200)):
        ledger.record_payment(
            lot=on["lot"],
            amount_cents=cents,
            received_on=today - timedelta(days=days),
            method="check",
            reference=f"991{days}",
            actor=SYSTEM,
        )
    body = _ask(phone, fake, "Did my last payment go through?")
    assert "$22.00 was received on" in body and "$11.00" not in body
    assert "check" not in body.lower() and "991" not in body and "http" not in body


@pytest.mark.parametrize(
    "intent,question,words",
    [
        ("my_home", "What's my lot number?", "Lot "),
        ("my_violations", "Do I have any violations?", "no open violation notice"),
        ("my_arc", "My ARC request", "architectural requests"),
        ("my_requests", "my questions to the board", "any open requests"),
        ("next_payment", "When is my next payment?", "owed"),
        ("decisions", "What did the board decide?", "resolution or approved minutes"),
        ("open_votes", "what can I vote on?", "No vote, election or survey is open"),
    ],
)
def test_the_answer_is_in_the_text_without_a_link(on, fake, phone, intent, question, words):
    body = _ask(phone, fake, question, intent=intent)
    assert words in body and "http" not in body and not _requests()


@pytest.mark.parametrize(
    "intent,question,words",
    [
        ("statement", "my statement", "Sign in to see your statement: http"),
        ("payment_method", "What's my payment method?", "Sign in to see how you pay: http"),
        ("waiting", "what do i need to do", "Sign in to see what's waiting for you: http"),
    ],
)
def test_what_needs_a_sign_in_is_named_with_its_link(on, fake, phone, intent, question, words):
    assert words in _ask(phone, fake, question, intent=intent)


def test_the_boards_lists_are_a_link_for_the_board_and_nothing_for_an_owner(on, fake, phone):
    _opt_in(on["board"], STRANGER, fake)
    question = "Which homes are past due?"
    said = _ask(phone, fake, question, sender=STRANGER, intent="past_due")
    assert "Sign in to see the homes past due: http" in said
    assert "past due:" not in _ask(phone, fake, question, intent="past_due")


def test_a_long_list_ends_at_a_whole_line_with_the_link(on):
    lines = [assistant_mine.Line(f"Request {n} about the fence, $1,234.56") for n in range(30)]
    mine = assistant_mine.Mine("my_arc", "H", lines, ("Open", "/arc/"))
    words = sms_helper.words_for(assistant.Answer("mine", mine=mine))
    assert words.split(" More: ")[0].endswith("$1,234.56") and words.endswith("/arc/")
    assert len(words) < 600
    more = assistant_mine.Line("3 more on the page.", more=True)
    mine.lines = [lines[0], more]
    words = sms_helper.words_for(assistant.Answer("mine", mine=mine))
    assert "3 more" not in words and words.endswith("/arc/")


def test_vendor_ratings_open_with_whose_they_are():
    lines = [assistant_mine.Line("Acme (Plumbing): 4.5 of 5")]
    lines.append(assistant_mine.Line(assistant_mine.VENDOR_NOTE, by_text=""))
    mine = assistant_mine.Mine("vendors", "H", lines, ("Open", "/v/"))
    words = sms_helper.words_for(assistant.Answer("mine", mine=mine))
    assert words.startswith("From residents' reviews, not a recommendation") and "Acme" in words


def test_a_board_member_gets_the_communitys_records_as_every_owner_sees_them(on, fake, phone):
    from comms.models import Audience, Event
    from documents.models import Document, Visibility
    from governance.models import Committee, Meeting, MeetingKind, Survey

    _opt_in(on["board"], STRANGER, fake)
    now = timezone.now()
    soon, past, today = now + timedelta(days=2), now - timedelta(days=9), timezone.localdate()
    by = {"created_by": on["board"]}
    with system_access("t"):
        Meeting.objects.create(
            kind=MeetingKind.EXECUTIVE, title="Closed session", starts_at=soon, **by
        )
        Meeting.objects.create(
            kind=MeetingKind.BOARD, title="Open meeting", starts_at=soon + timedelta(days=1), **by
        )
        for title, kind, who in (
            ("Minuted openly", MeetingKind.BOARD, Visibility.OWNERS),
            ("Minuted for us", MeetingKind.BOARD, Visibility.BOARD),
            ("Minuted closed", MeetingKind.EXECUTIVE, Visibility.BOARD),
        ):
            paper = Document.objects.create(title=title, visibility=who, **by)
            Meeting.objects.create(
                kind=kind, title=title, starts_at=past, minutes_document=paper, **by
            )
        Event.objects.create(title="Work session", starts_at=soon, audience=Audience.BOARD, **by)
        Event.objects.create(title="Picnic", starts_at=soon, **by)
        for title, who in (("Pool opens", Audience.MEMBERS), ("Hush", Audience.BOARD)):
            Announcement.objects.create(
                title=title, body="x", audience=who, published_by=on["board"]
            )
        for title, extra in (
            ("Path survey", {}),
            (
                "Inner survey",
                {
                    "audience": "committee",
                    "committee": Committee.objects.create(name="Gardens", **by),
                },
            ),
        ):
            Survey.objects.create(
                title=title,
                opens_on=today,
                closes_on=today + timedelta(days=5),
                status="open",
                **extra,
                **by,
            )
    with mock.patch("governance.services.minutes_approval", return_value=object()):
        said = [
            _ask(phone, fake, question, sender=STRANGER, intent=intent)
            for intent, question in (
                ("next_meeting", "When is the next meeting?"),
                ("events", "What's coming up?"),
                ("announcements", "Any news?"),
                ("decisions", "What did the board decide?"),
                ("open_votes", "Any open surveys?"),
            )
        ]
    shown = ("Open meeting", "Picnic", "Pool opens", "Minuted openly", "Path survey")
    for body, words in zip(said, shown, strict=True):
        assert words in body and "only for the board or a committee" in body, body
    everything = " ".join(said)
    for hidden in ("Closed session", "Work session", "Hush", "for us", "closed", "Inner survey"):
        assert hidden not in everything


def test_the_board_reads_the_replies_without_who_asked(on, fake, phone, client):
    """Owner 2027-01-02: "Include replies, because the board can see everything anyway"."""
    from community.models import AssistantQuestion
    from core import policy

    _charge(on["lot"], 12345)
    _ask(phone, fake, "What do I owe?")
    _ask(phone, fake, "What's my lot number?")
    with _answer_ai("none"):
        assistant.ask("Is there a pool rule?", actor=on["owner"])
    address = on["lot"].street_address
    assert address in _ask(phone, fake, "what lot is mine")
    client.force_login(on["board"])
    page = client.get(reverse("assistant_asked")).content.decode()
    assert "you owe $123.45" in page and "By text (3)" in page and "pool rule" in page
    assert "(their home)" in page and address not in page
    for secret in (NUMBER[2:], on["owner"].email, on["owner"].person.display_name):
        assert secret not in page
    only = client.get(reverse("assistant_asked") + "?by=text").content.decode()
    assert "you owe $123.45" in only and "pool rule" not in only
    assert AssistantQuestion.objects.filter(by_text=False, reply="").count() == 1
    client.force_login(on["owner"])
    assert client.get(reverse("assistant_asked")).status_code == 403
    # Whoever reads the replies may already see every home's account and violations.
    for permission in ("finance.view", "violation.view_all", "request.manage", "arc.view_all"):
        assert policy.PERMISSIONS["assistant.review"] <= policy.PERMISSIONS[permission]


def test_the_reply_about_a_forwarded_question_has_no_link_to_it(on, fake, phone):
    from community.models import AssistantQuestion

    said = _ask(phone, fake, "Who painted the entrance sign?")
    assert "/requests/" in said
    row = AssistantQuestion.objects.get()
    assert row.by_text and "(link)" in row.reply and "http" not in row.reply


def test_a_reply_that_cant_be_kept_still_goes_out(on, fake, phone):
    with mock.patch("community.assistant.keep_reply", side_effect=RuntimeError):
        assert "owed" in _ask(phone, fake, "What do I owe?")


def test_an_answer_is_short_plain_and_without_phone_numbers():
    words = sms_helper.fit(
        "Call \u201cthe office\u201d at 610-555-0123 \u2014 now \U0001f600", "/x/"
    )
    assert "555" not in words and words.isascii() and words.endswith("/x/")
    long = sms_helper.fit("word " * 400, "/x/")
    assert len(long) < sms_helper.MAX_REPLY + 80 and "... More: " in long


# --- To the board ----------------------------------------------------------------------------


def test_a_question_without_an_answer_goes_to_the_board_and_its_reply_is_texted(
    on, fake, phone, client
):
    phone.add("Who painted the entrance sign in 1987?")
    with _answer(outcome="not_found"):
        sms_helper.poll()
    [made] = _requests()
    assert made.requested_by == on["owner"] and made.lot == on["lot"]
    assert "Who painted the entrance sign" in made.description
    assert "by text message" in made.description
    body = _said(fake)
    page = reverse("request_detail", args=[made.pk])
    assert "I don't know the answer to that, so I've forwarded your question to the board" in body
    assert page in body
    client.force_login(on["board"])
    assert "Who painted the entrance sign" in client.get(reverse("inbox")).content.decode()

    fake.sent.clear()
    with system_access("t"):
        threads.post("request", made, body="It was Pat Example.", actor=on["board"])
    row = TextMessage.objects.unscoped("t").get(kind=texts.HELPER)
    assert row.user_id == on["owner"].pk
    noon = timezone.make_aware(datetime.datetime.combine(timezone.localdate(), datetime.time(12)))
    texts.send_queued(noon)
    body = _said(fake)
    assert page in body and "Pat Example" not in body and "Rusty" in body


def test_an_internal_note_and_a_request_made_in_the_portal_are_not_texted(on, fake, phone):
    phone.add("Who painted the sign?")
    with _answer(outcome="not_found"):
        sms_helper.poll()
    [made] = _requests()
    with system_access("t"):
        threads.post("request", made, body="Note", internal=True, actor=on["board"])
        HelperText.objects.unscoped("t").update(request=None)
        threads.post("request", made, body="Reply", actor=on["board"])
    assert not TextMessage.objects.unscoped("t").exists()


@pytest.mark.parametrize("fault", [ai.AIError("down"), RuntimeError("bug")])
def test_a_helper_that_cant_look_sends_the_question_on(on, fake, phone, fault):
    phone.add("When is the pool open?")
    with mock.patch("community.assistant.ask", side_effect=fault):
        sms_helper.poll()
    assert "can't look things up right now" in _said(fake) and len(_requests()) == 1


def test_a_long_message_goes_to_the_board_whole(on, fake, phone):
    phone.add("The streetlight is out. " * 20)
    sms_helper.poll()
    assert "forwarded" in _said(fake)
    assert _requests()[0].description.count("streetlight") == 20


def test_at_most_five_a_day_reach_the_board(on, fake, phone):
    with _answer(outcome="not_found"):
        for n in range(7):
            phone.add(f"Unanswerable question {n}?")
        sms_helper.poll()
    assert len(_requests()) == 5
    assert "add this one in the portal" in fake.sent[-1][1]


def test_someone_without_a_home_is_pointed_to_the_portal(on, fake, phone):
    _opt_in(on["board"], STRANGER, fake)
    fake.sent.clear()
    phone.add("Unanswerable?", sender=STRANGER)
    with _answer(outcome="not_found"):
        sms_helper.poll()
    assert "Please ask the board in the portal" in _said(fake) and not _requests()


# --- Who and what gets no answer -------------------------------------------------------------


def test_stop_ends_every_text_and_is_left_to_twilio_to_answer(on, fake, phone):
    phone.add("Stop.")
    sms_helper.poll()
    profile = _profile(on["owner"])
    assert not profile.sms_number and not profile.sms_opt_in and not fake.sent


@pytest.mark.parametrize(
    "words",
    [
        "HELP",
        "start",
        "Thanks!",
        "Thanks, that helped",
        "That's great, thanks",
        "ok, thank you so much",
        "",
        "\U0001f44d",
    ],
)
def test_carrier_words_and_thanks_get_no_answer(on, fake, phone, words):
    phone.add(words)
    with _answer(outcome="not_found") as ask:
        sms_helper.poll()
    assert not fake.sent and not ask.called and not _requests()


def test_an_unknown_number_is_told_once_how_to_be_known(on, fake, phone):
    phone.add("What does lot 1 owe?", sender=STRANGER)
    phone.add("Hello?", sender=STRANGER)
    with _answer(outcome="not_found") as ask:
        sms_helper.poll()
    assert "confirm your cell number" in _said(fake) and not ask.called


def test_a_former_owner_and_a_switched_off_login_are_strangers(on):
    assert sms_helper.person_at(NUMBER) == on["owner"]
    User.objects.filter(pk=on["owner"].pk).update(is_active=False)
    assert sms_helper.person_at(NUMBER) is None and not sms_helper.number_of(on["owner"].pk)


def test_two_people_on_one_phone_are_the_one_who_confirmed_last(on, fake):
    _opt_in(on["other"], NUMBER, fake)
    assert sms_helper.person_at(NUMBER) == on["other"]


def test_replies_stop_after_a_day_of_forty(on, fake, phone):
    for _ in range(sms_helper.REPLIES_PER_DAY):
        rate_limit.hit(f"sms-helper:{on['owner'].pk}", window=86400)
    phone.add("One more?")
    sms_helper.poll()
    assert not fake.sent


def test_before_the_launch_nobody_but_the_board_is_answered(on, fake, phone):
    phone.add("Hello there, a question?")
    with (
        mock.patch("comms.mailhold.active", return_value=True),
        mock.patch("comms.mailhold.number_allowed", return_value=False),
    ):
        sms_helper.poll()
    assert not fake.sent and not _requests()


def test_an_emergency_is_told_to_call_911_first(on, fake, phone):
    phone.add("I smell gas by the entrance, what do I do?")
    with _answer(outcome="not_found"):
        sms_helper.poll()
    assert _said(fake).startswith("If this is an emergency, call 911 now.")


# --- Once, also after a fault ------------------------------------------------------------------


def test_old_texts_are_not_answered(on, fake, phone):
    phone.add("From before?", at=timezone.now() - timedelta(hours=13))
    sms_helper.poll()
    Heartbeat.objects.filter(name=sms_helper.BEAT).delete()
    phone.add("Before it was switched on?", at=timezone.now() - timedelta(minutes=3))
    with mock.patch("comms.sms.drop_sample_reply") as drop:
        sms_helper.poll()
    assert not fake.sent and drop.call_count == 1


def test_one_cut_off_before_its_answer_is_taken_up_again_and_never_after(on, fake, phone):
    phone.add("A question?")
    with mock.patch("comms.sms_helper.handle", side_effect=RuntimeError("cut off")):
        assert sms_helper.poll()["failed"] == 1
    rows = HelperText.objects.unscoped("t")
    with _answer(outcome="answered", summary="Yes."):
        sms_helper.poll()
        assert not fake.sent  # another worker may still be on it
        rows.update(started_at=timezone.now() - timedelta(minutes=6))
        sms_helper.poll()
        assert len(fake.sent) == 1
        rows.update(
            state=HelperTextState.REPLYING, started_at=timezone.now() - timedelta(minutes=6)
        )
        sms_helper.poll()
    assert len(fake.sent) == 1


def test_a_question_sent_on_before_the_cut_makes_no_second_request(on, fake, phone):
    phone.add("Unanswerable?")
    with _answer(outcome="not_found"):
        with mock.patch("comms.sms_helper._reply", side_effect=RuntimeError("cut off")):
            sms_helper.poll()
        HelperText.objects.unscoped("t").update(started_at=timezone.now() - timedelta(minutes=6))
        sms_helper.poll()
    assert len(_requests()) == 1 and "forwarded" in _said(fake)


def test_nothing_is_kept_but_that_a_text_came(on, fake, phone):
    phone.add("A very private question?")
    with _answer(outcome="answered", summary="Yes."):
        found = sms_helper.poll()
    assert found["again"]
    row = HelperText.objects.for_user(on["owner"]).get()
    kept = " ".join(str(v) for v in HelperText.objects.unscoped("t").values_list().get())
    assert "private" not in kept and "5550123" not in kept
    assert row.state == HelperTextState.ANSWERED
    assert not HelperText.objects.for_user(on["board"]).exists()
    assert sms_helper.sent_since(timezone.now() - timedelta(minutes=5)) == 1
    assert sms_helper.forget(timezone.now() + timedelta(days=91)) == 1


@pytest.mark.parametrize("key", ["sms", "help_assistant", "sms_helper"])
def test_it_needs_all_three_switches(on, fake, phone, key):
    phone.add("A question?")
    features.set_feature(key, False, actor=SYSTEM)
    assert sms_helper.poll() == {"state": "off"} and not sms_helper.invitation(NUMBER)


def test_after_a_restore_nothing_is_answered_until_it_is_settled(on, fake, phone):
    phone.add("A question?")
    with mock.patch("core.restored.holding", return_value=True):
        assert sms_helper.poll() == {"held": True}
    assert not fake.sent


def test_the_worker_looks_again_only_while_someone_is_texting(on):
    from comms import tasks

    for again in (True, False):
        with (
            mock.patch("comms.sms_helper.poll", return_value={"again": again}),
            mock.patch.object(tasks.answer_texts_again, "configure") as later,
        ):
            tasks.answer_texts(0)
        assert later.called == again


# --- What the portal's own texts and pages say ------------------------------------------------


def test_an_urgent_text_invites_a_reply_under_each_persons_helper(on, fake):
    notice = sms.send_urgent_notice(actor=on["board"], message="Water is off.", link="home")
    sms.deliver_urgent_notice(notice.pk)
    assert _said(fake).endswith(f"Reply for help from Rusty, the portal's helper. {sms.STOP_NOTE}")


def test_a_payment_text_invites_a_reply_too(on, fake):
    community.set_text_choices(user=on["owner"], choices={"urgent": True, "payments": True})
    texts.payment_event("payment_received", user_ids=[on["owner"].pk], key="t:1")
    noon = timezone.make_aware(datetime.datetime.combine(timezone.localdate(), datetime.time(12)))
    texts.send_queued(noon)
    assert "Reply for help from Rusty, the portal's helper." in _said(fake)


def test_the_pages_say_so_only_while_it_is_on(on, client):
    page = client.get(reverse("text_terms")).content.decode()
    assert "Text us a question" in page and "AI assistant" in page
    client.force_login(on["owner"])
    with mock.patch("comms.text_info.sending_number", return_value="+12155550100"):
        assert "about-acorn-text" in client.get(reverse("about_acorn")).content.decode()
        assert "Rusty answers" in client.get(reverse("my_profile")).content.decode()
        features.set_feature("sms_helper", False, actor=SYSTEM)
        assert "Rusty answers" not in client.get(reverse("my_profile")).content.decode()
    assert "Text us a question" not in client.get(reverse("text_terms")).content.decode()


# --- Reading from Twilio ------------------------------------------------------------------------


@pytest.fixture
def twilio():
    keys = {
        "SMS_PROVIDER": "twilio",
        "SMS_ACCOUNT_SID": "ACtest",
        "SMS_AUTH_TOKEN": "TESTONLY",  # nosec B105
        "SMS_FROM": "+12155550100",
    }
    with mock.patch("core.credentials.get", side_effect=lambda k: keys.get(k, "")):
        yield


class _Body(io.BytesIO):
    status = 201


def _opener(*answers):
    opener = mock.Mock()
    opener.open.side_effect = [
        a if isinstance(a, Exception) else _Body(json.dumps(a).encode()) for a in answers
    ]
    return mock.patch("comms.sms.urllib.request.build_opener", return_value=opener), opener


def _row(**kw):
    return {
        "sid": "SM1",
        "from": NUMBER,
        "to": "+12155550100",
        "direction": "inbound",
        "body": "Hi there",
        "date_sent": "Thu, 31 Dec 2026 15:00:00 +0000",
        **kw,
    }


def test_twilios_list_is_read_and_odd_entries_are_passed_over(twilio):
    since = datetime.datetime(2026, 12, 31, 14, tzinfo=datetime.UTC)
    rows = [
        _row(),
        _row(sid="SM2", direction="outbound-api"),
        _row(sid="SM3", date_sent="Thu, 31 Dec 2026 13:00:00 +0000"),
        _row(sid="SM4", date_sent=None),
        _row(sid="SM5", **{"from": "PIZZA"}),
        None,
    ]
    patched, opener = _opener({"messages": rows})
    with patched:
        found = sms.read_incoming(since)
    assert [t.ref for t in found] == ["SM1"] and found[0].body == "Hi there"
    url = opener.open.call_args.args[0].full_url
    assert "To=%2B12155550100" in url and "DateSent%3E=2026-12-31" in url


def test_texts_past_the_first_page_are_read_from_twilio_itself_only(twilio):
    since = datetime.datetime(2026, 12, 31, 14, tzinfo=datetime.UTC)
    old = _row(sid="SM9", date_sent="Thu, 31 Dec 2026 13:00:00 +0000")
    patched, opener = _opener(
        {"messages": [_row()], "next_page_uri": "https://evil.example/x?PageToken=abc"},
        {"messages": [_row(sid="SM2"), old], "next_page_uri": "/2010/x?PageToken=def"},
    )
    with patched:
        found = sms.read_incoming(since)
    assert [t.ref for t in found] == ["SM1", "SM2"]  # and no third page: it would be older
    second = opener.open.call_args_list[1].args[0].full_url
    assert second.startswith("https://api.twilio.com/") and second.endswith("?PageToken=abc")


def test_twilio_not_answering_fails_the_job_so_it_is_reported(twilio):
    patched, _ = _opener(OSError("down"))
    with patched, pytest.raises(sms.SmsError):
        sms.read_incoming(timezone.now())


@pytest.mark.parametrize(
    "url,taken", [("https://demo.twilio.com/welcome/sms/reply", 1), ("https://example.org/x", 0)]
)
def test_only_twilios_sample_reply_is_taken_off_the_number(twilio, url, taken):
    patched, opener = _opener({"incoming_phone_numbers": [{"sid": "PN1", "sms_url": url}]}, {})
    with patched:
        sms.TwilioProvider().drop_sample_reply()
    assert opener.open.call_count == 1 + taken


def test_the_communitys_announcements_are_in_reach_without_a_page(on):
    """``ask`` runs with no request: the records it reads must cope with that."""
    Announcement.objects.create(title="Pool opens", body="Soon", published_by=on["board"])
    for intent in assistant_mine.TEXTED:
        assistant_mine.answer(intent, on["owner"], None, "what's new?", by_text=True)


# --- The reviews' points -----------------------------------------------------------------------


def test_the_helper_speaks_as_itself_never_as_the_communitys_default(on, fake, phone):
    phone.add("Who are you?")
    sms_helper.poll()
    body = _said(fake)
    assert body.startswith("Rusty: ") and "Acorn" not in body and "Duncan" not in body


@pytest.mark.parametrize(
    "typed,sent",
    [
        ("up to 6\u00bd feet", "up to 6 1/2 feet"),
        ("1\u00bc inch", "1 1/4 inch"),
        ("7.1\u20117.3", "7.1-7.3"),
        ("6\u22128 PM", "6-8 PM"),
        ("8 \u00d7 10 shed, 6\u2032 tall", "8 x 10 shed, 6' tall"),
        ("Jos\u00e9's caf\u00e9", "Jose's cafe"),
        ("5\u20ac7", "5 7"),
    ],
)
def test_no_figure_changes_on_its_way_into_a_text(typed, sent):
    assert sms_helper.plain(typed) == sent


def test_steps_never_push_out_the_answer_and_its_source(on):
    step = assistant.Steps("Send a request", "1. Open it.", "1. Open it.", "", ("Go", "/arc/"))
    quote = assistant.Quote("Declaration, Section 7.2", "x", "/documents/1/")
    both = assistant.Answer("answered", summary="Approval first.", quotes=[quote], steps=[step])
    words = sms_helper.words_for(both)
    assert (
        words.startswith("Approval first.") and "Section 7.2" in words and "/documents/1/" in words
    )
    only = sms_helper.words_for(assistant.Answer("answered", summary="Like this:", steps=[step]))
    assert "Send a request: 1. Open it." in only and only.endswith("/arc/")


def test_a_note_and_a_scan_nobody_compared_are_said(on):
    quote = assistant.Quote("Declaration", "x", "/documents/1/", read_once=True)
    words = sms_helper.words_for(
        assistant.Answer("answered", summary="Yes.", note="The Bylaws don't say.", quotes=[quote])
    )
    assert "The Bylaws don't say." in words and "Read from a scan" in words


@pytest.mark.parametrize(
    "words",
    [
        "There is a fire at the entrance",
        "smoke coming from the shed",
        "someone broke in",
        "I see smoke",
    ],
)
def test_plain_emergency_words_are_known(words):
    assert sms_helper.EMERGENCY.search(words)


def test_a_fire_pit_is_no_emergency():
    assert not sms_helper.EMERGENCY.search("Can I have a fire pit or a fire place?")


def test_a_strangers_emergency_is_told_to_call_911_even_after_the_months_answer(on, fake, phone):
    phone.add("Hello?", sender=STRANGER)
    phone.add("There is a fire!", sender=STRANGER)
    sms_helper.poll()
    assert len(fake.sent) == 2 and fake.sent[1][1].startswith("If this is an emergency, call 911")


def test_a_full_day_never_uses_up_a_strangers_own_answer(on, fake, phone):
    with mock.patch.object(sms_helper, "STRANGERS_PER_DAY", 0):
        phone.add("Hello?", sender=STRANGER)
        sms_helper.poll()
    assert not fake.sent
    phone.add("Hello again?", sender=STRANGER)
    sms_helper.poll()
    assert "confirm your cell number" in _said(fake)


@pytest.mark.parametrize(
    "words",
    [
        "opt-out",
        "'STOP'",
        "Stop texting me, please",
        "Don\u2019t text me again",
        "Please stop texting me",
        "stop these messages now",
    ],
)
def test_asking_to_stop_in_a_sentence_stops_too(on, fake, phone, words):
    phone.add(words)
    sms_helper.poll()
    assert not _profile(on["owner"]).sms_number and not fake.sent


@pytest.mark.parametrize("words", ["When will the noise stop?", "stop sign is missing"])
def test_a_question_about_stopping_is_a_question(words):
    assert not sms_helper.STOP_ASKED.fullmatch(words.lower().strip("?"))


def test_a_stop_from_before_the_number_was_confirmed_again_changes_nothing(on, fake, phone):
    phone.add("STOP", at=timezone.now() - timedelta(hours=2))
    sms_helper.poll()
    assert _profile(on["owner"]).sms_number == NUMBER


@pytest.mark.parametrize("held", [True, False])
def test_what_came_in_while_it_was_off_or_held_is_never_answered(on, fake, phone, held):
    phone.add("A question?", at=timezone.now() - timedelta(minutes=2))
    if held:
        with mock.patch("core.restored.holding", return_value=True):
            sms_helper.poll()
    else:
        features.set_feature("sms_helper", False, actor=SYSTEM)
        sms_helper.poll()
        features.set_feature("sms_helper", True, actor=SYSTEM, _agreed=True)
    sms_helper.poll()
    assert not fake.sent


def test_a_test_system_answers_its_test_phone_only(on, fake, phone):
    phone.add("A question?")
    with (
        mock.patch("core.environment.sms_target", return_value=STRANGER),
        _answer(outcome="answered", summary="Yes."),
    ):
        sms_helper.poll()
        assert not fake.sent and sms.answers(STRANGER) and not sms.answers(NUMBER)


def test_a_fault_in_the_invitation_never_costs_the_text(on, fake):
    community.set_text_choices(user=on["owner"], choices={"urgent": True, "payments": True})
    texts.payment_event("payment_received", user_ids=[on["owner"].pk], key="t:2")
    noon = timezone.make_aware(datetime.datetime.combine(timezone.localdate(), datetime.time(12)))
    with mock.patch("comms.sms_helper.invitation", side_effect=RuntimeError("bug")):
        texts.send_queued(noon)
    assert "Reply for help" not in _said(fake)


def test_a_question_closed_without_a_reply_is_announced_once(on, fake, phone, client):
    phone.add("Unanswerable?")
    with _answer(outcome="not_found"):
        sms_helper.poll()
    [made] = _requests()
    assert sms_helper.forget(timezone.now() + timedelta(days=91)) == 0  # still open
    sms_helper.board_resolved(made, on["board"])
    sms_helper.board_resolved(made, on["board"])
    row = TextMessage.objects.unscoped("t").get(kind=texts.HELPER)
    assert row.about == "board_closed" and "closed" in texts.compose(row.about)


def test_a_login_without_a_home_is_told_so(on):
    mine = assistant_mine.Mine(
        "balance", "Your account", [assistant_mine.Line(assistant_mine.NO_HOME)]
    )
    words = sms_helper.words_for(assistant.Answer("mine", mine=mine))
    assert "Sign in to see that" not in words


def test_its_runs_never_crowd_the_list_of_latest_runs():
    from core import job_log

    assert {"answer_texts", "answer_texts_again"} <= job_log.often()


def test_a_stop_in_words_counts_even_while_held_after_a_restore(on, fake, phone):
    phone.add("please stop texting me")
    with mock.patch("core.restored.holding", return_value=True):
        assert sms_helper.poll() == {"held": True}
    assert not _profile(on["owner"]).sms_number


def test_a_failed_read_while_held_still_moves_the_start(on, fake):
    before = Heartbeat.objects.get(name=sms_helper.BEAT).at
    with (
        mock.patch("core.restored.holding", return_value=True),
        mock.patch("comms.sms.read_incoming", side_effect=sms.SmsError("down")),
        pytest.raises(sms.SmsError),
    ):
        sms_helper.poll()
    assert Heartbeat.objects.get(name=sms_helper.BEAT).at > before


def test_other_numbers_never_keep_an_emergency_from_its_answer(on, fake, phone):
    for _ in range(sms_helper.STRANGERS_PER_DAY):
        rate_limit.hit("sms-helper-strangers", window=86400)
    phone.add("There is a fire!", sender=STRANGER)
    sms_helper.poll()
    assert _said(fake).startswith("If this is an emergency, call 911")


def test_a_cut_between_the_request_and_its_link_leaves_no_request(on, fake, phone):
    phone.add("Unanswerable?")
    row = HelperText.objects.create(
        ref="SMx", received_at=timezone.now(), started_at=timezone.now(), user=on["owner"]
    )
    made = []
    real = assistant.send_to_board

    def cut_after(*args, **kwargs):
        made.append(real(*args, **kwargs))
        raise RuntimeError("cut")

    with (
        mock.patch.object(assistant, "send_to_board", cut_after),
        pytest.raises(RuntimeError),
    ):
        sms_helper.to_board(on["owner"], "Unanswerable?", row, why="I don't know")
    assert made and not _requests()


def test_nobody_is_invited_while_no_text_can_be_sent(on):
    with mock.patch("comms.sms.can_send", return_value=False):
        assert not sms_helper.available() and not sms_helper.invitation(NUMBER)


# --- Is it ready, and what became of the last texts (owner 2027-01-02) ---------------------


def _why():
    return list(HelperText.objects.unscoped("t").values_list("state", "why"))


@pytest.fixture
def test_system():
    with mock.patch("comms.testmail.active", return_value=True):
        yield


def _tester(user, phone):
    return Tester.objects.create(email=user.email, phone=phone)


@pytest.mark.parametrize(
    "body,sender,why",
    [
        ("Please stop texting me", NUMBER, HelperTextWhy.STOP),
        ("HELP", NUMBER, HelperTextWhy.KEYWORD),
        ("Thanks!", NUMBER, HelperTextWhy.THANKS),
        ("A question?", STRANGER, HelperTextWhy.UNKNOWN),
    ],
)
def test_the_reason_for_no_usual_answer_is_kept(on, fake, phone, body, sender, why):
    phone.add(body, sender=sender)
    sms_helper.poll()
    assert [w for _, w in _why()] == [why]


def test_the_other_reasons_are_kept_too(on, fake, phone):
    phone.add("A question?", sender=STRANGER)
    phone.add("Another question?", sender=STRANGER)
    sms_helper.poll()
    assert _why()[1] == ("ignored", HelperTextWhy.UNKNOWN_AGAIN)
    phone.add("A third?")
    with mock.patch("core.rate_limit.over", return_value=True):
        sms_helper.poll()
    assert _why()[2] == ("ignored", HelperTextWhy.DAY_LIMIT)


@pytest.mark.parametrize(
    "result,why",
    [
        (sms.SendResult(ok=False, opted_out=True), HelperTextWhy.OPTED_OUT),
        (sms.SendResult(ok=False, reason="no_answer"), HelperTextWhy.NO_ANSWER),
        (sms.SendResult(ok=False), HelperTextWhy.REFUSED),
    ],
)
def test_an_answer_that_didnt_go_out_says_why(on, fake, phone, result, why):
    phone.add("A question?")
    with (
        _answer(outcome="answered", summary="Yes."),
        mock.patch.object(type(fake), "send", return_value=result),
    ):
        sms_helper.poll()
    assert _why() == [("failed", why)]


def test_a_test_system_without_a_testers_phone_says_so(on, fake, phone, test_system):
    """What happened on the first real try: two texts, no answer, and nothing said why."""
    phone.add("When is trash day?")
    sms_helper.poll()
    assert not fake.sent and _why() == [("ignored", HelperTextWhy.TEST_PHONE)]
    found = sms_helper.status(on["board"])
    assert not found["ready"] and "no tester's phone is set" in " ".join(found["missing"])
    assert "answers only its testers' phones" in found["texts"][0][1]
    _tester(on["owner"], NUMBER)
    found = sms_helper.status(on["owner"])
    assert found["ready"] and "a text from your phone is answered" in " ".join(found["notes"])
    _tester(on["board"], STRANGER)
    assert "isn't confirmed" in " ".join(sms_helper.status(on["board"])["notes"])


def test_the_whole_way_on_a_test_system_through_a_messaging_service(on, twilio, test_system):
    """From Twilio's list to the answer handed to Twilio, nothing faked but the network."""
    _tester(on["owner"], NUMBER)
    now = timezone.now()
    row = _row(
        body="Can I put up a fence?",
        date_sent=now.strftime("%a, %d %b %Y %H:%M:%S +0000"),
        messaging_service_sid="MGtest",
        status="received",
    )
    patched, opener = _opener({"messages": [row]}, {"sid": "SM2"})
    with (
        patched,
        mock.patch("comms.sms.provider", _REAL_PROVIDER),
        mock.patch("comms.sms_helper.sms.drop_sample_reply"),
        _answer(outcome="answered", summary="Fences need approval first."),
    ):
        sms_helper.poll(now + timedelta(seconds=5))
    sent = opener.open.call_args_list[1].args[0].data.decode()
    assert "To=%2B12155550123" in sent and "Fences+need+approval+first" in sent
    assert _why() == [("answered", "")]


def test_the_status_names_what_is_off_and_when_it_last_looked(on, fake, phone):
    sms_helper.poll()
    found = sms_helper.status(on["board"])
    assert found["ready"] and found["looked"] and found["since"] and not found["texts"]
    assert "lately" not in " ".join(found["notes"])
    Heartbeat.objects.filter(name=sms_helper.LOOKED).update(at=timezone.now() - timedelta(hours=1))
    assert "lately" in " ".join(sms_helper.status(on["board"])["notes"])
    Heartbeat.objects.update(at=timezone.now())
    Heartbeat.objects.filter(name=sms_helper.LOOKED).delete()
    assert "Just turned on" in " ".join(sms_helper.status(on["board"])["notes"])
    features.set_feature("help_assistant", False, actor=SYSTEM)
    found = sms_helper.status(on["board"])
    assert [str(m) for m in found["missing"]] == [
        "Help assistant (AI) is off. A board member turns it on."
    ]


def test_a_failed_read_is_no_look(on, fake):
    with (
        mock.patch("comms.sms.read_incoming", side_effect=sms.SmsError("down")),
        pytest.raises(sms.SmsError),
    ):
        sms_helper.poll()
    assert not Heartbeat.objects.filter(name=sms_helper.LOOKED).exists()


@pytest.mark.parametrize(
    "state,tries,minutes,words",
    [
        ("new", 1, 1, "Being answered now"),
        ("new", 1, 9, "tried again"),
        ("new", 3, 9, "went wrong each time"),
        ("replying", 1, 9, "may not have arrived"),
        ("ignored", 1, 9, "No answer needed"),
    ],
)
def test_a_text_without_a_result_is_said_too(on, state, tries, minutes, words):
    at = timezone.now() - timedelta(minutes=minutes)
    HelperText.objects.create(ref="x", received_at=at, started_at=at, state=state, tries=tries)
    assert words in sms_helper.status(on["board"])["texts"][0][1]


def test_the_card_is_for_the_board_and_sysadmins_without_who_or_what(on, fake, phone, client):
    phone.add("Unanswerable secret?")
    with _answer(outcome="not_found"):
        sms_helper.poll()
    client.force_login(on["board"])
    page = client.get(reverse("urgent_notice")).content.decode()
    card = page.split('data-testid="helper-status"')[1].split("</section>")[0]
    assert "sent to the Inbox" in card
    assert "secret" not in card and NUMBER[-4:] not in card and on["owner"].email not in card
    assert not sms_helper.may_see_status(on["owner"])


def test_the_switch_says_whom_a_test_system_answers(on, client, test_system):
    client.force_login(on["board"])
    address = reverse("setup_step", args=["features"])
    assert "answers only the phones on its Testers page" in client.get(address).content.decode()
    with mock.patch("comms.testmail.active", return_value=False):
        assert "on its Testers page" not in client.get(address).content.decode()


def test_no_testers_phone_links_to_the_testers_page_for_a_sysadmin(on, rf, test_system):
    from comms.templatetags.app_alerts import text_alerts_panel

    request = rf.get("/")
    request.user = on["board"]
    request.session = {
        sms.NOTE_KEY: {"level": "danger", "text": sms.REFUSED_WORDS["no_test_phone"]}
    }
    need = text_alerts_panel({"request": request})["note_need"]
    assert need.url() == reverse("testers")
    assert not need.link(on["owner"])["url"]
