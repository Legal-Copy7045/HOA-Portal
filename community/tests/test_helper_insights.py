"""Helper insights (D-HELPER-INSIGHTS, owner 2026-12-18: "I'd like to be able
to see what persona is in use the most, what type of questions are getting
asked and some general analytics on the helper"; the owner chose a page inside
System administration). Counts only, one dimension per row, never text or who
asked; a sysadmin page; topics from a fixed word list; groups of one or two
people shown as "fewer than 3". Gemini is faked throughout: no network."""

# ruff: noqa: F811  (the fixtures come from test_assistant)
from __future__ import annotations

import datetime
import html as html_lib
import re
from unittest import mock

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from community import assistant_insights as insights
from community.models import AssistantQuestion, AssistantTally, Role
from community.tests.factories import LotFactory, make_member
from community.tests.test_assistant import ai_key, board, fake_answer, on, owner  # noqa: F401
from core import sysadmin
from core.models import AIUsage

pytestmark = pytest.mark.django_db
PHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Mobile/15E148"
COMPUTER = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0"


@pytest.fixture
def admin():
    return make_member(roles=[Role.SYSADMIN])


def _ask(client, question="Can I put in a fence?", **headers):
    with mock.patch(
        "core.ai.answer_question",
        side_effect=lambda q, ps, pages, **_k: fake_answer(
            passages=[next(p["id"] for p in ps if p["label"].endswith("5.1(c)"))]
        ),
    ):
        return client.post(reverse("assistant_ask"), {"question": question}, **headers)


def _tally() -> dict[tuple[str, str], int]:
    return {(t.dimension, t.value): t.count for t in AssistantTally.objects.all()}


def _no_keeping():
    from community import rules

    real = rules.rule

    def no_keeping(key, *a, **kw):
        return "0" if key == "assistant.keep_days" else real(key, *a, **kw)

    return mock.patch.object(rules, "rule", side_effect=no_keeping)


# --- What is counted --------------------------------------------------------------------------


def _two_more_logins():
    """A question keeps its helper only when three people or more have that helper (#333)."""
    for n in (1, 2):
        make_member(lots=[LotFactory(street_address=f"{n} Example Loop")])


def test_a_question_is_counted_one_dimension_at_a_time(client, on, owner):
    _two_more_logins()
    client.force_login(owner)
    _ask(client, HTTP_USER_AGENT=PHONE, HTTP_REFERER="http://testserver/arc/new/")
    got = _tally()
    assert {k: v for k, v in got.items() if k[0] != "hour"} == {
        ("outcome", "answered"): 1,
        ("audience", "resident"): 1,
        ("topic", "arc"): 1,
        ("helper", "acorn"): 1,
        ("device", "phone"): 1,
        ("page", "arc"): 1,
    }
    assert sum(v for k, v in got.items() if k[0] == "hour") == 1
    # Counts only: no row holds text, a login or two dimensions at once.
    for t in AssistantTally.objects.all():
        assert t.dimension in {"outcome", "audience", "topic", "helper", "device", "page", "hour"}
        assert "fence" not in t.value.lower()
    names = {f.name for f in AssistantTally._meta.get_fields()}
    assert names == {"id", "day", "dimension", "value", "count"}
    row = AssistantQuestion.objects.get()
    assert (row.topic, row.helper) == ("arc", "acorn")


def test_the_same_question_twice_adds_to_the_same_rows(client, on, owner):
    client.force_login(owner)
    _ask(client, HTTP_USER_AGENT=COMPUTER)
    _ask(client, HTTP_USER_AGENT=COMPUTER)
    got = _tally()
    assert got[("topic", "arc")] == 2 and got[("device", "computer")] == 2
    assert got[("page", "help")] == 2  # no referrer: the helper's own page


def test_counts_are_kept_even_when_the_board_keeps_no_questions(client, on, owner):
    client.force_login(owner)
    with _no_keeping():
        _ask(client)
    assert not AssistantQuestion.objects.exists()
    assert _tally()[("topic", "arc")] == 1


def test_a_helpful_tap_is_counted_once_on_the_questions_topic(client, on, owner):
    _two_more_logins()
    client.force_login(owner)
    _ask(client)
    question = AssistantQuestion.objects.get()
    url = reverse("assistant_feedback", args=[question.pk])
    client.post(url, {"helpful": "no"})
    client.post(url, {"helpful": "yes"})  # the first tap stands
    got = _tally()
    assert got[("rated", "unhelpful")] == 1 and ("rated", "helpful") not in got
    assert got[("topic_unhelpful", "arc")] == 1 and got[("helper_unhelpful", "acorn")] == 1


def test_sending_to_the_board_is_counted_by_topic(client, on, owner):
    client.force_login(owner)
    _ask(client, "Can I rent out my house?")
    client.post(reverse("assistant_send", args=[1]), {"message": "Can I rent out my house?"})
    got = _tally()
    assert got[("sent", "board")] == 1 and got[("topic_sent", "renting")] == 1


@pytest.mark.parametrize(
    "question,topic",
    [
        ("When is my monthly charge due?", "money"),
        ("Is there a late fee?", "money"),
        ("How tall can a backyard fence be?", "arc"),
        ("Can I build a shed?", "arc"),
        ("What day is recycling picked up?", "trash"),
        ("Can I park a work truck in my driveway?", "parking"),
        ("How many dogs can we have?", "pets"),
        ("When is the next board meeting?", "meetings"),
        ("Who mows the land behind the basin?", "stormwater"),
        ("What does a resale certificate cost?", "selling"),
        ("Do I need to tell the board if I rent my house?", "renting"),
        ("How do I reset my password?", "portal"),
        ("Hello there", "other"),
    ],
)
def test_topics_come_from_the_word_list(question, topic):
    assert insights.topic_of(question) == topic


def test_the_page_asked_from_is_only_the_first_part_of_an_address_on_this_site(rf):
    def page(referrer):
        return insights.page_of(rf.get("/help/assistant/ask/", HTTP_REFERER=referrer))

    assert page("http://testserver/my-account/") == "account"
    assert page("http://testserver/") == "dashboard"
    assert page("http://testserver/somewhere-new/1/") == "other"
    assert page("https://elsewhere.example/arc/") == "help"
    assert insights.device_of(rf.get("/", HTTP_USER_AGENT=PHONE)) == "phone"
    assert insights.device_of(rf.get("/")) == ""


def test_counts_older_than_two_years_go_with_the_daily_clean_up():
    today = timezone.localdate()
    old = today - datetime.timedelta(days=insights.KEEP_DAYS + 1)
    AssistantTally.objects.create(day=old, dimension="topic", value="arc", count=3)
    AssistantTally.objects.create(day=today, dimension="topic", value="arc", count=1)
    from community import assistant

    assistant.purge()
    assert list(AssistantTally.objects.values_list("day", flat=True)) == [today]


def test_a_count_that_fails_never_costs_the_answer(client, on, owner):
    client.force_login(owner)
    with mock.patch.object(insights, "_add", side_effect=RuntimeError("db")):
        reply = _ask(client)
    assert reply.status_code == 200 and b"assistant-quote" in reply.content


def test_a_bad_referrer_or_a_failed_count_never_costs_a_rating_or_a_board_request(
    client, on, owner
):
    # Release review 0.148 (SIR-601/602): the whole count, even reading the
    # page it was asked from, is inside the guard; ratings and sends too.
    client.force_login(owner)
    reply = _ask(client, HTTP_REFERER="http://[oops/arc/")
    assert reply.status_code == 200 and b"assistant-quote" in reply.content
    question = AssistantQuestion(topic="arc", helper="acorn", asked_at=timezone.now())
    with mock.patch.object(insights, "_add", side_effect=RuntimeError("db")):
        insights.record_feedback(question, True)
        insights.record_sent("Can I build a shed?")


# --- The page ---------------------------------------------------------------------------------


def _seed(day=None, **counts):
    day = day or timezone.localdate()
    for key, n in counts.items():
        dimension, value = key.split("__")
        AssistantTally.objects.create(day=day, dimension=dimension, value=value, count=n)


def test_only_a_sysadmin_opens_helper_insights(client, admin, board, owner):
    url = reverse("helper_insights")
    assert Client().get(url).status_code == 302  # signed out: to sign in
    for who in (board, owner):
        client.force_login(who)
        assert client.get(url).status_code == 403
    client.force_login(admin)
    assert client.get(url).status_code == 200


def test_the_page_shows_topics_helpers_and_what_is_worth_a_look(client, admin):
    _seed(
        outcome__answered=8,
        outcome__not_found=4,
        audience__resident=10,
        audience__staff=2,
        topic__arc=7,
        topic__money=5,
        topic_gap__arc=4,
        topic_unhelpful__money=3,
        rated__unhelpful=3,
        rated__helpful=5,
        helper__acorn=12,
        device__phone=9,
        device__computer=3,
        page__account=6,
        hour__20=12,
    )
    AIUsage.objects.create(
        feature="assistant", model="gemini-flash-latest", cost_micros=1_250_000, ok=True
    )
    client.force_login(admin)
    page = client.get(reverse("helper_insights"))
    html = page.content.decode()
    assert page.status_code == 200
    assert page["Cache-Control"].count("no-store")
    assert 'data-testid="hi-topic-arc"' in html and 'data-testid="hi-topic-money"' in html
    # Owner 2026-12-20: what it couldn't answer comes first, with its own section.
    assert 'data-testid="hi-unanswered"' in html
    assert "<strong>4 of 12</strong> in the last 30 days" in html
    assert html.index('data-testid="hi-unanswered"') < html.index('data-testid="hi-topics"')
    assert html.index('data-testid="hi-topics"') < html.index('data-testid="hi-tiles"')
    assert '3 "Not helpful" taps on dues and payments' in html
    assert 'data-testid="hi-helper-acorn"' in html
    assert "gemini-flash-latest" in html and "$1.25" in html
    assert "My account" in html
    # A sysadmin who is not on the board gets no link to the board's question list.
    assert reverse("assistant_asked") not in html


def test_the_board_link_from_worth_a_look_filters_what_people_asked(client, on, board):
    day = timezone.make_aware(datetime.datetime.combine(timezone.localdate(), datetime.time()))
    AssistantQuestion.objects.create(
        asked_at=day,
        audience="resident",
        text="How tall can a fence be?",
        outcome="not_found",
        topic="arc",
    )
    AssistantQuestion.objects.create(
        asked_at=day,
        audience="resident",
        text="When are dues due?",
        outcome="not_found",
        topic="money",
    )
    client.force_login(board)
    html = client.get(reverse("assistant_asked") + "?topic=arc&outcome=not_found").content
    assert b"How tall can a fence be?" in html and b"When are dues due?" not in html
    assert b'data-testid="asked-topic"' in html


def test_periods_and_the_change_on_the_period_before(client, admin):
    today = timezone.localdate()
    _seed(outcome__answered=10)
    _seed(day=today - datetime.timedelta(days=40), outcome__answered=5)
    data = insights.insights(admin, 30)
    assert data["questions"] == 10 and data["change"] == 100  # 5 in the 30 days before
    data = insights.insights(admin, 90)
    assert data["questions"] == 15 and data["bucket"] == 7
    data = insights.insights(admin, 365)
    assert data["bucket"] == 30
    assert insights.insights(admin, 12345)["window"].days == 30  # only the three periods
    client.force_login(admin)
    assert client.get(reverse("helper_insights") + "?days=abc").status_code == 200


def test_fewer_than_three_people_are_never_counted_exactly():
    assert insights.people_shown(0) == "0"
    assert insights.people_shown(1) == "fewer than 3"
    assert insights.people_shown(2) == "fewer than 3"
    assert insights.people_shown(3) == "3"


def test_people_per_helper_come_from_the_logins_choices_once_they_exist(client, admin):
    # D-PERSONAS: each login's own pick ("" = the community's default) and the
    # first-use question's answers; groups of one or two shown as "fewer than 3".
    from accounts.models import User

    picked = [make_member(lots=[LotFactory(street_address=f"{n} Delta Court")]) for n in (1, 2, 3)]
    User.objects.filter(pk__in=[m.pk for m in picked]).update(helper="marina", helper_asked=True)
    kept = make_member(lots=[LotFactory(street_address="4 Delta Court")])
    User.objects.filter(pk=kept.pk).update(helper="", helper_asked=True)
    data = insights.insights(admin, 30)
    by_key = {h["key"]: h for h in data["helpers"]}
    assert data["choices"]["default"] == "acorn" and by_key["acorn"]["default"]
    assert by_key["marina"]["people"] == 3 and by_key["marina"]["people_shown"] == "3"
    assert (
        by_key["acorn"]["people"]
        == User.objects.filter(is_active=True).exclude(helper="marina").count()
    )
    funnel = data["choices"]["funnel"]
    assert funnel["asked"] == "4" and funnel["picked"] == "3" and funnel["kept"] == "fewer than 3"
    waiting = User.objects.filter(is_active=True, helper_asked=False).count()
    assert funnel["not_yet"] == insights.people_shown(waiting)
    assert insights.people_shown(2) == "fewer than 3" and insights.people_shown(0) == "0"
    client.force_login(admin)
    html = client.get(reverse("helper_insights")).content.decode()
    assert 'data-testid="hi-helper-marina"' in html and "Picked another" in html
    assert "until the choosable helpers arrive" not in html


def test_the_page_never_names_who_asked(client, admin, on, owner):
    client.force_login(owner)
    _ask(client)
    client.force_login(admin)
    html = client.get(reverse("helper_insights")).content.decode()
    assert owner.email not in html and "Hillcrest" not in html


def test_system_administration_has_a_helper_insights_card(client, admin, board):
    assert sysadmin.BY_SLUG["helper"].permission == insights.PERMISSION
    assert sysadmin.url("helper") == reverse("helper_insights")
    _seed(outcome__answered=4)
    client.force_login(admin)
    html = client.get(reverse("sysadmin_home")).content.decode()
    assert 'data-testid="area-helper"' in html and "4 questions in 30 days" in html
    client.force_login(board)
    assert b'data-testid="area-helper"' not in client.get(reverse("sysadmin_home")).content


def test_example_questions_are_shown_only_to_who_may_read_the_questions(client, admin):
    # Release review 0.148 (BUG-001/EXP-001): the kept questions' words are the
    # board's (assistant.review); a sysadmin off the board sees counts only.
    _seed(topic__arc=7)
    example = "Can I build a pergola?"
    with mock.patch.object(insights, "_examples", return_value={"arc": example}) as got:
        client.force_login(admin)
        html = client.get(reverse("helper_insights")).content.decode()
        assert example not in html and not got.called
        both = make_member(roles=[Role.SYSADMIN], board=True)
        client.force_login(both)
        assert example in client.get(reverse("helper_insights")).content.decode()


def test_a_board_member_without_the_sysadmin_role_is_refused():
    other = make_member(board=True, lots=[LotFactory(street_address="9 Gamma Court")])
    from core import policy

    assert not policy.can(other, insights.PERMISSION)


# --- Owner 2026-12-20: "It's more important I know what questions didn't get an answer than
# those that did", "help easily tune the AI with topics that get asked. It has to be easy". ------


def _kept(text: str, n: int = 1, outcome: str = "not_found", topic: str = "other"):
    day = timezone.now()
    for _ in range(n):
        AssistantQuestion.objects.create(
            asked_at=day, audience="resident", text=text, outcome=outcome, topic=topic
        )


@pytest.fixture
def both():
    """A sysadmin who is also on the board: reads the questions and edits the guide."""
    return make_member(roles=[Role.SYSADMIN], board=True)


def test_question_types_list_the_unanswered_first(client, admin):
    _seed(topic__money=9, topic__arc=5, topic__pets=3, topic_gap__arc=2, topic__other=4)
    client.force_login(admin)
    html = client.get(reverse("helper_insights")).content.decode()
    rows = [html.index(f'data-testid="hi-topic-{k}"') for k in ("arc", "money", "other", "pets")]
    assert rows == sorted(rows)  # arc (2 unanswered) before money (9 asked, all answered)
    assert "Didn&#x27;t fit a topic" in html  # its own row now, not a footnote
    assert 'aria-label="5 questions, 2 not answered"' in html


def test_a_sysadmin_off_the_board_sees_unanswered_counts_by_topic_only(client, admin):
    _seed(outcome__not_found=3, outcome__answered=1, topic_gap__pets=3, topic__pets=4)
    _kept("Is the clubhouse open on Sundays?", 3)
    client.force_login(admin)
    html = client.get(reverse("helper_insights")).content.decode()
    assert 'data-testid="hi-unanswered-topics"' in html and "Pets" in html
    assert "clubhouse" not in html and 'data-testid="hi-gap"' not in html
    assert reverse("helper_insights_answer") not in html


def test_the_board_sees_the_questions_grouped_and_answers_one_in_one_step(client, both):
    _seed(outcome__not_found=3, outcome__answered=2)
    _kept("Is the clubhouse open on Sundays?", 2)
    _kept("is the clubhouse open sundays")
    client.force_login(both)
    html = client.get(reverse("helper_insights")).content.decode()
    assert 'data-testid="hi-gap"' in html and "Is the clubhouse open on Sundays?" in html
    assert "asked 3 times" in html and 'data-testid="hi-gap-answer"' in html
    assert f'action="{reverse("helper_insights_answer")}"' in html
    assert reverse("assistant_asked") + "?outcome=unanswered" in html

    got = client.post(
        reverse("helper_insights_answer"),
        {
            "question": "Is the clubhouse open on Sundays?",
            "wordings": "is the clubhouse open sundays",
            "answer": "There is no clubhouse: the common land is the stormwater basin.",
        },
    )
    assert got.status_code == 302 and got["Location"].endswith("#unanswered")
    from audit.models import AuditEvent
    from community import community_guide as cg
    from community.models import GuideEntry

    entry = GuideEntry.objects.get(question="Is the clubhouse open on Sundays?")
    assert entry.key.startswith(cg.QA_PREFIX) and entry.saved_by_id == both.pk
    assert "is the clubhouse open sundays" in entry.wordings
    assert AuditEvent.objects.filter(action="community_guide.saved").exists()
    # Answered now: the group leaves the list.
    html = client.get(reverse("helper_insights")).content.decode()
    assert "Is the clubhouse open on Sundays?" not in html


def test_answering_takes_both_roles_a_post_and_the_guide_switched_on(client, admin, board, both):
    url = reverse("helper_insights_answer")
    data = {"question": "Is the clubhouse open?", "answer": "There is no clubhouse."}
    assert Client().post(url, data).status_code == 302  # signed out: to sign in
    for who in (admin, board):  # sysadmin alone, board alone
        client.force_login(who)
        assert client.post(url, data).status_code == 403
    client.force_login(both)
    assert client.get(url).status_code == 405
    from core.models import FeatureSetting

    FeatureSetting.objects.update_or_create(key="community_guide", defaults={"enabled": False})
    assert client.post(url, data).status_code == 404
    from community.models import GuideEntry

    assert not GuideEntry.objects.exists()


def test_a_blank_answer_opens_the_guides_form_with_what_was_typed(client, both):
    client.force_login(both)
    got = client.post(
        reverse("helper_insights_answer"),
        {"question": "Is the clubhouse open?", "wordings": "clubhouse hours", "answer": " "},
    )
    html = got.content.decode()
    assert got.status_code == 400 and "Write the answer." in html
    assert "Is the clubhouse open?" in html and "clubhouse hours" in html
    assert f'action="{reverse("community_guide_answer")}"' in html


def test_a_rule_shaped_question_is_left_to_the_documents(client, both):
    _seed(outcome__not_found=2)
    _kept("Can I park my boat in the driveway?", 2)
    client.force_login(both)
    html = client.get(reverse("helper_insights")).content.decode()
    assert 'data-testid="hi-gap-rule"' in html and 'data-testid="hi-gap-answer"' not in html


def test_groups_follow_the_period_and_a_second_save_adds_nothing(client, both):
    """Stand-in review SIR-002/003/504: the groups cover the chosen period, as the count above
    them; a second Save (or another board member first) never makes a second answer; the page
    comes back on the period it was on."""
    from community.services import set_rule
    from core.policy import SYSTEM

    # Questions past their keeping time are never listed (#412), so keep them longer here.
    set_rule(key="assistant.keep_days", value="90", actor=SYSTEM)
    _kept("Is the clubhouse open on Sundays?", 2)
    old = AssistantQuestion.objects.create(
        asked_at=timezone.now() - datetime.timedelta(days=60),
        audience="resident",
        text="Where is the dog park?",
        outcome="not_found",
        topic="pets",
    )
    client.force_login(both)
    html = client.get(reverse("helper_insights")).content.decode()
    assert "clubhouse open on Sundays" in html and old.text not in html
    assert old.text in client.get(reverse("helper_insights") + "?days=90").content.decode()
    from community.models import GuideEntry

    data = {
        "question": "Is the clubhouse open on Sundays?",
        "answer": "There is no clubhouse.",
        "days": "90",
    }
    first = client.post(reverse("helper_insights_answer"), data)
    assert first["Location"].endswith("?days=90#unanswered")
    second = client.post(reverse("helper_insights_answer"), data)
    assert second.status_code == 302
    assert GuideEntry.objects.filter(question="Is the clubhouse open on Sundays?").count() == 1


def test_every_wording_saved_is_shown_before_saving(client, both):
    """Stand-in review SIR-001/501: the wordings that go into the guide are on the form."""
    _kept("Is the clubhouse open on Sundays?", 3)
    for i in range(9):
        _kept(f"clubhouse open on sunday number {i}")
    client.force_login(both)
    html = client.get(reverse("helper_insights")).content.decode()
    shown = html[html.index('data-testid="hi-gap-wordings"') :]
    shown = shown[: shown.index("</p>")]
    for i in range(9):
        assert f"number {i}" in shown


def test_a_long_kept_question_is_cut_to_the_guides_length_and_answered(client, both):
    """Release stand-in review SIR-501: Acorn keeps questions up to 300 characters, the
    guide's question is shorter; Answer it cuts it as the guide does, saves, and the group
    leaves the list."""
    from community import community_guide as cg
    from community.models import GuideEntry

    # The 200-character cut ends on a space ("... and on "): saved trimmed, compared trimmed.
    long = "Is the clubhouse open on Sundays " + "and on holidays " * 16
    assert cg.MAX_QUESTION < len(long.strip()) <= 300
    _kept(long.strip(), 2)
    client.force_login(both)
    got = client.post(
        reverse("helper_insights_answer"),
        {"question": long, "answer": "There is no clubhouse.", "days": "30"},
    )
    assert got.status_code == 302
    saved = GuideEntry.objects.get(key__startswith=cg.QA_PREFIX)
    assert long.strip()[: cg.MAX_QUESTION].endswith(" ")
    assert saved.question == long.strip()[: cg.MAX_QUESTION].strip()
    assert cg.is_answered(long)
    html = client.get(reverse("helper_insights")).content.decode()
    assert "and on holidays and on holidays" not in html


def test_the_already_answered_check_is_repeated_under_the_lock(both):
    """Release stand-in review SIR-001/502: two quick saves of one question both pass the
    view's early check; save_answer looks again after taking the numbering lock."""
    from community import community_guide as cg
    from community.models import GuideEntry

    cg.save_answer(None, question="Where is the dog park?", answer="Behind lot 12.", actor=both)
    with pytest.raises(cg.AlreadyAnswered):
        cg.save_answer(
            None,
            question="where is the dog park?",
            answer="Next to the basin.",
            actor=both,
            refuse_answered=True,
        )
    # The guide's own form refuses a new one too, on the form, keeping what was typed.
    client = Client()
    client.force_login(both)
    got = client.post(
        reverse("community_guide_answer"),
        {"question": "Where is the dog park?", "answer": "Elsewhere.", "section": "qa"},
    )
    assert (
        got.status_code == 400
        and "already has an answer in the Community guide" in got.content.decode()
    )
    assert GuideEntry.objects.filter(question__iexact="where is the dog park?").count() == 1


# --- Catch-up #333 and #378 --------------------------------------------------------------------


def test_the_boards_questions_are_counted_together_whatever_the_day_called_them(admin):
    """#333 SIR-050: the assistant records board and manager as "staff"; the page counted
    "board" and "manager" only, so the board's share was always 0."""
    from community import assistant

    assert assistant._audience(make_member(board=True)) in insights.STAFF
    _seed(outcome__answered=9, audience__resident=4, audience__staff=3, audience__board=2)
    data = insights.insights(admin, 30)
    assert data["owners_count"] == 4 and data["board_count"] == 5
    assert [(w["label"], w["count"]) for w in data["who"]] == [
        ("Owners and residents", 4),
        ("Board and manager", 5),
    ]
    assert "hi-c5" in str(data["chart"])


def test_the_last_short_stretch_of_the_chart_says_how_long_it_is(admin):
    """#333 SIR-607: 90 days in weeks ends with 6 days, 365 in months with 5."""
    for days, words in ((90, "(6 days)"), (365, "(5 days)")):
        assert words in str(insights.insights(admin, days)["chart"])
    assert "days)" not in str(insights.insights(admin, 30)["chart"])


def test_the_nightly_word_learning_is_no_answer_but_is_a_cost(admin):
    """#333 SIR-605."""
    for feature, micros in (("assistant", 1_000_000), ("assistant_words", 500_000)):
        AIUsage.objects.create(feature=feature, model="gemini-x", cost_micros=micros, ok=True)
    data = insights.insights(admin, 30)
    assert [m["answers"] for m in data["models"]] == [1]
    assert data["months"]["bars"][-1]["dollars"] == 1.5


def test_a_helper_only_one_or_two_people_have_is_not_kept_with_a_question(admin, owner):
    """#333 BUG-002: it would tell who asked, and so would its number of questions."""
    from accounts.models import User

    User.objects.filter(pk=owner.pk).update(helper="marina")
    assert insights.helper_kept("marina") == ""
    _seed(outcome__answered=6, helper__marina=6, helper_unhelpful__marina=1)
    row = next(h for h in insights.insights(admin, 30)["helpers"] if h["key"] == "marina")
    assert row["questions_shown"] == "not shown" and row["people_shown"] == "fewer than 3"
    assert row["helpful"] is None and row["people_width"] == 100
    # Nor can it be worked out from the page's total: the next smallest is hidden with it.
    _seed(helper__acorn=9, helper__basil=20)
    rows = {h["key"]: h for h in insights.insights(admin, 30)["helpers"]}
    assert [k for k, h in rows.items() if h["questions_shown"] == "not shown"] != ["marina"]
    for n in (1, 2):
        other = make_member(lots=[LotFactory(street_address=f"{n} Delta Court")])
        User.objects.filter(pk=other.pk).update(helper="marina")
    assert insights.helper_kept("marina") == "marina"
    row = next(h for h in insights.insights(admin, 30)["helpers"] if h["key"] == "marina")
    assert row["questions_shown"] == 6 and row["helpful"] == 0


def test_a_failed_helper_lookup_keeps_the_questions_topic(client, on, owner, monkeypatch):
    """#333 SIR-531."""
    from community import assistant

    def broken(*_a, **_k):
        raise RuntimeError("x")

    monkeypatch.setattr(insights, "helper_for", broken)
    pk = assistant._record_question("When are dues due?", "resident", "answered", [], actor=owner)
    row = AssistantQuestion.objects.get(pk=pk)
    assert row.topic == "money" and row.helper == ""


def test_a_question_refused_while_the_ai_is_off_is_counted_as_unanswered(on, owner, monkeypatch):
    """#333 SIR-604: an outage shows on the page."""
    from community import assistant
    from core import ai_usage

    monkeypatch.setattr(ai_usage, "usable", lambda: False)
    with pytest.raises(assistant.AssistantError):
        assistant.ask("How tall can a fence be?", actor=owner)
    assert AssistantTally.objects.get(dimension="outcome").value == "failed"
    # One person's first ten a day are kept, no more.
    for _ in range(12):
        with pytest.raises(assistant.AssistantError):
            assistant.ask("Can my tenant Morgan Hillcrest use the pool?", actor=owner)
    kept = AssistantQuestion.objects.filter(outcome="failed").values_list("text", flat=True)
    assert len(kept) == 10 and not any("Hillcrest" in text for text in kept)


def test_the_link_lists_every_question_the_count_covers(client, on, board):
    """#378 SIR-505."""
    day = timezone.now()
    for text, outcome in (
        ("How tall can a fence be?", "not_found"),
        ("When is trash day?", "failed"),
        ("Who is on the board?", "answered"),
    ):
        AssistantQuestion.objects.create(
            asked_at=day, audience="resident", text=text, outcome=outcome, topic="other"
        )
    client.force_login(board)
    html = client.get(reverse("assistant_asked") + "?outcome=unanswered").content.decode()
    assert "fence be" in html and "trash day" in html and "Who is on the board?" not in html


def test_an_answer_typed_after_someone_elses_is_not_lost(client, both):
    """#378 SIR-503: the guide's form opens with both, and saving changes the one answer."""
    from community import community_guide as cg
    from community.models import GuideEntry

    cg.save_answer(None, question="Where is the dog park?", answer="There is none.", actor=both)
    client.force_login(both)
    data = {"question": "where is the dog park?", "answer": "Try the township park.", "days": "30"}
    got = client.post(reverse("helper_insights_answer"), data)
    page = got.content.decode()
    assert got.status_code == 409 and "answered in the meantime" in page
    assert "There is none.\n\nTry the township park." in page
    entry = GuideEntry.objects.get()
    assert page.count(f'action="{reverse("community_guide_answer", args=[entry.key])}"') == 2
    # The other questions of the group come along, each once.
    got = client.post(
        reverse("helper_insights_answer"), {**data, "wordings": "dog run\nDog Run\nis there a park"}
    )
    assert re.search(r">\s*dog run\nis there a park\s*</textarea>", got.content.decode())
    # The same answer with other questions of the group: those are still kept.
    data["answer"] = "There is none."
    got = client.post(reverse("helper_insights_answer"), {**data, "wordings": "dog run"})
    assert got.status_code == 409
    assert re.search(r">\s*There is none\.\s*</textarea>", got.content.decode())
    # The same words again: nothing to keep.
    got = client.post(reverse("helper_insights_answer"), {**data, "answer": "There is none."})
    assert got.status_code == 302
    # Nor with a wording longer than the guide keeps, once it is there.
    long = "where can the dog run " * 12
    cg.save_answer(
        entry.key,
        question="Where is the dog park?",
        answer="There is none.",
        wordings=long,
        actor=both,
    )
    got = client.post(reverse("helper_insights_answer"), {**data, "wordings": long})
    assert got.status_code == 302
    # Nor with a line break, which a form sends as two characters.
    cg.save_answer(None, question="Is there a pool?", answer="No.\nTry the park.", actor=both)
    again = {"question": "Is there a pool?", "answer": "No.\r\nTry the park."}
    assert client.post(reverse("helper_insights_answer"), again).status_code == 302


@pytest.mark.parametrize("first", ["answer", "guidance"])
def test_an_answer_and_guidance_for_acorn_are_never_joined(client, both, first):
    """0.177.0: owners read an answer and never the guidance, so what was typed as one is
    never put under the other: the form keeps the words and says what stands in the way."""
    from community import community_guide as cg
    from community.models import GuideEntry

    cg.save_answer(
        None,
        question="Where is the dog park?",
        answer="Saved first.",
        actor=both,
        guidance=first == "guidance",
    )
    client.force_login(both)
    data = {"question": "Where is the dog park?", "answer": "Typed later.", "days": "30"}
    other = {"answer": "guidance", "guidance": "answer"}[first]
    got = client.post(reverse("helper_insights_answer"), {**data, "kind": other})
    page = got.content.decode()
    assert got.status_code == 409 and "Nothing is saved yet." in page
    assert "Typed later." in page and "Saved first." not in page
    assert cg.answered_words(data["question"]) in html_lib.unescape(page)
    assert f'action="{reverse("community_guide_answer")}"' in page
    # The same kind is joined, and stays that kind when saved.
    got = client.post(reverse("helper_insights_answer"), {**data, "kind": first})
    assert "Saved first.\n\nTyped later." in got.content.decode()
    assert f'name="kind" value="{first}"' in got.content.decode()
    assert GuideEntry.objects.count() == 1


def test_a_group_asked_in_many_ways_leaves_the_list_once_answered(client, both):
    """#378 SIR-504."""
    for i in range(20):
        _kept(f"clubhouse open on sunday number {i}")
    client.force_login(both)
    html = client.get(reverse("helper_insights")).content.decode()
    form = re.search(
        r'name="question" value="([^"]*)".*?name="wordings" value="([^"]*)"', html, re.S
    )
    client.post(
        reverse("helper_insights_answer"),
        {
            "question": form.group(1),
            "wordings": form.group(2).replace("&#10;", "\n"),
            "answer": "There is no clubhouse.",
        },
    )
    assert "sunday number" not in client.get(reverse("helper_insights")).content.decode()


def test_no_kept_questions_means_no_talk_of_examples(client, both):
    """#333 SIR-530."""
    _seed(outcome__answered=2, topic__arc=2)
    client.force_login(both)
    with _no_keeping():
        html = client.get(reverse("helper_insights")).content.decode()
    assert "The board keeps no questions" in html and "Type and an example" not in html


def test_a_helpful_tap_counts_for_the_helper_the_question_did_not_keep(owner, monkeypatch):
    """#574: the question keeps its helper only from three users on; the count is always kept."""
    seen = []
    monkeypatch.setattr(insights, "_add", lambda day, keys, *a, **k: seen.append(list(keys)))
    question = AssistantQuestion(topic="arc", helper="", asked_at=timezone.now())
    insights.record_feedback(question, True, helper="marina")
    question.helper = "acorn"
    insights.record_feedback(question, True, helper="marina")
    assert ("helper_helpful", "marina") in seen[0] and ("helper_helpful", "acorn") in seen[1]
