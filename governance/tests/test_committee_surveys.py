"""Committee surveys (D114): a committee's members run surveys for their own
committee, on the homeowner side, with no board or staff power."""

import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Person
from community.tests.factories import LotFactory, make_member
from core import policy
from core.my_items import items_for
from core.scoping import system_access
from governance import services, surveys
from governance.models import Survey

pytestmark = pytest.mark.django_db


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


@pytest.fixture
def w():
    board = make_member(board=True)
    data = {
        "board": board,
        "social_member": make_member(lots=[LotFactory()]),
        "social_member2": make_member(lots=[LotFactory()]),
        "garden_member": make_member(lots=[LotFactory()]),
        "owner": make_member(lots=[LotFactory()]),
    }
    social = services.create_committee(name="Social", actor=board)
    garden = services.create_committee(name="Garden", actor=board)
    for key, committee in (
        ("social_member", social),
        ("social_member2", social),
        ("garden_member", garden),
    ):
        services.appoint_committee_member(committee, person=_person(data[key]), actor=board)
    data.update(social=social, garden=garden)
    return data


def _dates(days=7):
    today = timezone.localdate()
    return {"opens_on": today, "closes_on": today + datetime.timedelta(days=days)}


def _make(w, who="social_member", committee="social", question=True):
    survey = surveys.create_committee_survey(
        w[committee], title="Summer party", intro="Ideas?", actor=w[who], **_dates()
    )
    if question:
        surveys.add_question(
            survey, kind="single", prompt="Day?", choices=["Sat", "Sun"], actor=w[who]
        )
        surveys.add_question(survey, kind="text", prompt="Notes?", actor=w[who])
    return survey


def _answers(survey):
    q = {x.kind: x for x in survey.questions.prefetch_related("choices")}
    return {
        q["single"].pk: [str(q["single"].choices.first().pk)],
        q["text"].pk: ["Bring lemonade"],
    }


def test_member_runs_the_whole_survey(w):
    survey = _make(w)
    assert survey.committee_id == w["social"].pk and survey.audience == "committee"
    assert not survey.anonymous and not survey.share_results
    surveys.update_survey(
        survey,
        title="Summer party 2",
        intro="",
        audience="committee",
        opens_on=survey.opens_on,
        closes_on=survey.closes_on,
        anonymous=True,  # ignored: committee surveys are always named
        share_results=True,
        actor=w["social_member"],
    )
    survey.refresh_from_db()
    assert survey.title == "Summer party 2" and not survey.anonymous and not survey.share_results
    surveys.open_survey(survey, actor=w["social_member"])
    surveys.submit_response(survey, answers=_answers(survey), actor=w["social_member2"])
    surveys.close_survey(survey, actor=w["social_member"])
    assert surveys.results_visible(survey, w["social_member2"])
    data = surveys.results(survey, include_text=True)
    assert data["responses"] == 1 and data["audience"] == 2
    for action in ("survey.created", "survey.opened", "survey.responded", "survey.closed"):
        assert AuditEvent.objects.filter(action=action).exists()
    assert AuditEvent.objects.get(action="survey.created").metadata["committee"] == (w["social"].pk)


def test_other_committee_members_owners_and_outsiders_cannot_create_or_run(w):
    for who in ("garden_member", "owner"):
        with pytest.raises(PermissionDenied):
            surveys.create_committee_survey(w["social"], title="No", actor=w[who], **_dates())
    survey = _make(w)
    for fn in (
        lambda who: surveys.add_question(survey, kind="text", prompt="x", actor=w[who]),
        lambda who: surveys.open_survey(survey, actor=w[who]),
        lambda who: surveys.close_survey(survey, actor=w[who]),
    ):
        for who in ("garden_member", "owner"):
            with pytest.raises(PermissionDenied):
                fn(who)


def test_a_retired_committee_cannot_start_a_survey(w):
    services.set_committee_active(w["social"], active=False, actor=w["board"])
    with pytest.raises(surveys.SurveyError):
        surveys.create_committee_survey(w["social"], title="x", actor=w["board"], **_dates())


def test_board_cannot_make_a_committee_survey_through_the_board_form(w):
    with pytest.raises(surveys.SurveyError):
        surveys.create_survey(title="x", audience="committee", actor=w["board"], **_dates())


def test_board_keeps_full_control(w):
    survey = _make(w)
    surveys.open_survey(survey, actor=w["board"])
    surveys.close_survey(survey, actor=w["board"])
    assert surveys.can_view(survey, w["board"])
    assert surveys.results_visible(survey, w["board"])
    assert survey in surveys.visible_surveys(w["board"])


def test_audience_and_notifications_are_the_committee_only(w, mailoutbox, client):
    survey = _make(w)
    assert surveys.audience_people(survey) == {
        _person(w["social_member"]).pk,
        _person(w["social_member2"]).pk,
    }
    surveys.open_survey(survey, notify=True, actor=w["social_member"])
    assert not surveys.in_audience(survey, w["garden_member"])
    assert not surveys.in_audience(survey, w["owner"])
    assert surveys.in_audience(survey, w["social_member2"])
    titles = [i.title for i in items_for(w["social_member2"])]
    assert "Survey: Summer party" in titles
    assert "Survey: Summer party" not in [i.title for i in items_for(w["garden_member"])]


def test_pages_cross_committee_is_404_and_results_are_scoped(w, client):
    survey = _make(w)
    surveys.open_survey(survey, actor=w["social_member"])
    surveys.submit_response(survey, answers=_answers(survey), actor=w["social_member2"])
    surveys.close_survey(survey, actor=w["social_member"])
    url = reverse("survey_detail", args=[survey.pk])
    question = survey.questions.first()
    for who in ("garden_member", "owner"):
        client.force_login(w[who])
        assert client.get(url).status_code == 404
        assert client.get(reverse("survey_results", args=[survey.pk])).status_code == 404
        assert client.post(reverse("survey_action", args=[survey.pk, "close"])).status_code in (
            403,
            404,
        )
        assert client.post(
            reverse("survey_question_action", args=[question.pk, "remove"])
        ).status_code in (403, 404)
        assert client.post(
            reverse("committee_survey_create", args=[w["social"].pk])
        ).status_code in (
            403,
            404,
        )
        listing = client.get(reverse("voting") + "?type=surveys")
        assert b"Summer party" not in listing.content
        committee_page = client.get(reverse("committee_detail", args=[w["social"].pk]))
        assert committee_page.status_code == 404
    client.force_login(w["social_member2"])
    assert client.get(reverse("survey_results", args=[survey.pk])).status_code == 200
    assert b"Summer party" in client.get(reverse("voting") + "?type=surveys&status=past").content
    # Committee members never get the board-only CSV or sharing.
    assert client.get(reverse("survey_export", args=[survey.pk])).status_code == 403
    assert client.post(reverse("survey_action", args=[survey.pk, "share"])).status_code == 403


def test_committee_member_without_board_role_stays_on_the_homeowner_side(w, client):
    """No board or staff menu, no board pages, yet the survey works end to end."""
    member = w["social_member"]
    assert policy.BOARD not in policy.roles_for(member).groups
    client.force_login(member)
    page = client.get(reverse("committee_detail", args=[w["social"].pk]))
    assert page.status_code == 200
    assert b"New survey for this committee" in page.content
    nav = page.context["nav"]
    assert not nav["work_sections"] and not nav["board_page"]
    assert nav["work_label"] != "Board" or not nav["work_sections"]
    assert b"board-strip" not in page.content
    # Create, add a question, open and close: all member-side pages.
    today = timezone.localdate()
    created = client.post(
        reverse("committee_survey_create", args=[w["social"].pk]),
        {
            "cs-title": "Picnic",
            "cs-intro": "",
            "cs-opens_on": today.isoformat(),
            "cs-closes_on": (today + datetime.timedelta(days=5)).isoformat(),
        },
    )
    assert created.status_code == 302
    survey = Survey.objects.get(title="Picnic")
    detail_url = reverse("survey_detail", args=[survey.pk])
    detail = client.get(detail_url)
    assert detail.status_code == 200
    assert not detail.context["nav"]["board_page"] and not detail.context["nav"]["work_sections"]
    # D-REWORK (0.113): the draft's details are a card of their own, edited from inside it.
    assert b"Edit the details" in detail.content
    assert b'name="s-audience"' not in detail.content
    assert (
        client.post(
            reverse("survey_action", args=[survey.pk, "question"]),
            {"new-prompt": "Where?", "new-kind": "text"},
        ).status_code
        == 302
    )
    assert client.post(reverse("survey_action", args=[survey.pk, "open"])).status_code == 302
    survey.refresh_from_db()
    assert survey.status == "open"
    assert client.post(reverse("survey_action", args=[survey.pk, "close"])).status_code == 302
    survey.refresh_from_db()
    assert survey.status == "closed"
    # Board and staff pages stay closed to this member.
    # 0.78.0: their own committees are My committees (the old address forwards).
    assert client.get(reverse("committees")).url == reverse("my_committees")
    assert client.get(reverse("my_committees")).status_code == 200
    for name in ("accounting", "reports", "invitations", "setup_home"):
        assert client.get(reverse(name)).status_code in (302, 403, 404), name
    # No board work for them in My items.
    assert all(getattr(i, "side", "home") != "board" for i in items_for(member))
