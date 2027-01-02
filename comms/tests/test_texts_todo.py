"""Owner 2027-01-02: "Review your text message settings", a to-do for each person who
may choose texts. Not part of the setup steps; Dismiss hides it for good, and so does
reviewing the settings."""

# ruff: noqa: F811 - pytest fixtures imported by name

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from comms import sms
from comms.tests.test_sms import FakeProvider, _opt_in, fake, sms_on, w  # noqa: F401 - fixtures
from comms.tests.test_text_people import people  # noqa: F401 - fixture
from community import checklist
from community import services as community
from community.models import HelpMark, Role
from community.tests.factories import LotFactory, UserFactory, make_member
from core import policy
from core.models import FeatureSetting
from core.my_items import TEXTS_KIND, items_for
from core.scoping import system_access

pytestmark = pytest.mark.django_db
TITLE = "Review your text message settings"
NUMBER = "215-555-0123"
DISMISS = reverse("texts_todo_dismiss")


@pytest.fixture(autouse=True)
def joined_earlier(monkeypatch):
    """Logins made by the fixtures joined a month ago: not in their setup visit."""
    create, joined = UserFactory._create, timezone.now() - datetime.timedelta(days=30)
    monkeypatch.setattr(
        UserFactory, "_create", lambda model, **kw: create(model, **{"date_joined": joined, **kw})
    )


def _asked(user) -> bool:
    return any(i.kind == TEXTS_KIND for i in items_for(user))


def test_owner_sees_it_on_the_dashboard_and_dismiss_is_for_good(client, w, fake, sms_on):
    owner = w["owner"]
    client.force_login(owner)
    page = client.get(reverse("home")).content.decode()
    assert TITLE in page and 'form="texts-dismiss"' in page and 'id="texts-dismiss"' in page
    assert reverse("my_profile") + "#text-choices" in page
    response = client.post(DISMISS, {"from": "home"}, follow=True)
    assert response.redirect_chain[0][0] == reverse("home")
    page = response.content.decode()
    assert TITLE not in page and "texts-dismiss" not in page
    client.post(DISMISS)  # a second press (another tab) changes nothing
    assert HelpMark.objects.filter(user=owner, key=checklist.TEXTS).count() == 1
    # For good: also after the number is taken off, and a year on (the mark has no end).
    _opt_in(owner, NUMBER, fake)
    community.stop_sms(user=owner)
    assert not _asked(owner)


def test_dismissing_is_each_persons_own(client, w, fake, sms_on):
    client.force_login(w["owner"])
    client.post(DISMISS)
    assert not _asked(w["owner"])
    assert _asked(w["other"]) and _asked(w["board"])


def test_board_member_dismisses_it_from_my_items(client, w, fake, sms_on):
    client.force_login(w["board"])
    page = client.get(reverse("my_items") + "?side=all").content.decode()
    assert TITLE in page and 'id="texts-dismiss"' in page
    response = client.post(DISMISS, {"from": "my_items"})
    assert response["Location"] == reverse("my_items")
    page = client.get(reverse("my_items") + "?side=all").content.decode()
    assert TITLE not in page and "texts-dismiss" not in page


def test_board_dashboard_offers_dismiss(client, w, fake, sms_on, monkeypatch):
    """It comes after the board's work, so it is drawn once that list is short enough."""
    review = [i for i in items_for(w["board"]) if i.kind == TEXTS_KIND]
    monkeypatch.setattr("core.my_items.items_for_request", lambda request: review)
    client.force_login(w["board"])
    page = client.get(reverse("home")).content.decode()
    assert TITLE in page and 'id="texts-dismiss"' in page and 'form="texts-dismiss"' in page


def test_everyone_who_may_choose_texts_is_asked_and_may_dismiss(client, people, fake, sms_on):
    logins = {n: u for n, u in people.items() if n not in ("lot", "account")}
    asked = {name for name, user in logins.items() if _asked(user)}
    assert asked == {n for n, u in logins.items() if policy.can(u, "sms.opt_in")}
    assert {"household", "view_only", "tenant", "board", "manager"} <= asked
    for name in asked:
        client.force_login(people[name])
        assert client.post(DISMISS).status_code == 302
        assert not _asked(people[name]), name


def test_not_asked_while_texts_are_off_or_cannot_be_sent(w, fake):
    assert not _asked(w["owner"])  # the board has not switched texts on
    FeatureSetting.objects.create(key="sms", enabled=True)
    assert _asked(w["owner"])
    fake.available = False  # no provider details: nothing to choose yet
    assert not _asked(w["owner"])


def test_someone_who_gets_no_texts_is_refused(client, w, fake, sms_on):
    auditor = make_member(roles=[Role.AUDITOR])
    assert not _asked(auditor)
    client.force_login(auditor)
    assert client.post(DISMISS).status_code == 403
    assert not HelpMark.objects.filter(user=auditor).exists()


def test_sign_in_and_post_only(client, w, fake, sms_on):
    assert client.post(DISMISS)["Location"].startswith(reverse("account_login"))
    client.force_login(w["owner"])
    assert client.get(DISMISS).status_code == 405


def _hours_ago(hours):
    return timezone.now() - datetime.timedelta(hours=hours, minutes=1)


def test_it_waits_until_after_the_setup_visit(w, fake, sms_on):
    from community import owner_setup as wiz
    from community.models import OwnerSetupProgress

    owner = w["owner"]
    for step in (wiz.HOME, wiz.REACH, wiz.PAY, wiz.HELPER, wiz.DONE):
        wiz.mark(owner, step)
    assert not _asked(owner)
    with system_access("t"):
        OwnerSetupProgress.objects.filter(person__user=owner).update(
            finished_at=_hours_ago(checklist.HOLD_HOURS),
            last_step_at=_hours_ago(checklist.HOLD_HOURS),
        )
    assert _asked(owner)


def test_it_waits_while_the_setup_steps_are_left_midway(w, fake, sms_on):
    """SIR-801: no finish to count from, so the last step taken counts."""
    from community import owner_setup as wiz
    from community.models import OwnerSetupProgress

    owner = w["owner"]
    wiz.mark(owner, wiz.HOME)
    assert not _asked(owner)
    with system_access("t"):
        OwnerSetupProgress.objects.filter(person__user=owner).update(
            last_step_at=_hours_ago(checklist.HOLD_HOURS)
        )
    assert _asked(owner)


@pytest.mark.parametrize("who", ["tenant", "manager", "owner"])
def test_a_new_login_is_not_asked_on_its_first_visit(who, people, fake, sms_on):
    """SIR-801: a tenant and the manager have no owner setup steps."""
    user = people[who]
    assert _asked(user)
    user.date_joined = timezone.now()
    user.save(update_fields=["date_joined"])
    assert not _asked(user)


def test_not_asked_while_the_message_hold_refuses_the_code(w, fake, sms_on, monkeypatch):
    """SIR-802: before sign-ups open only the board's codes go out."""
    from comms import mailhold

    monkeypatch.setattr(mailhold, "active", lambda: True)
    monkeypatch.setattr(mailhold, "signups_open", lambda: False)
    assert not _asked(w["owner"])
    assert _asked(w["board"])
    monkeypatch.setattr(mailhold, "signups_open", lambda: True)
    assert _asked(w["owner"])


def test_not_asked_during_a_recovery_lock(w, fake, sms_on, monkeypatch):
    """SIR-803: every change of texts is refused until the lock ends."""
    from accounts import recovery

    until = timezone.now() + datetime.timedelta(hours=1)
    monkeypatch.setattr(recovery, "locked_until", lambda user: until)
    monkeypatch.setattr(recovery, "lock_floor", lambda: 24)
    assert not _asked(w["owner"])
    monkeypatch.setattr(recovery, "lock_floor", lambda: 0)  # the board switched the lock off
    assert _asked(w["owner"])


def test_it_ranks_after_everything_else(w, fake, sms_on):
    """SIR-804: optional, so never the top step while anything else waits."""
    from core import dashboard_zones as zones
    from core.my_items import HOME, Item, priority

    review = next(i for i in items_for(w["owner"]) if i.kind == TEXTS_KIND)
    setup = Item("My home", "Finish setting up", "", "/x/", kind="checklist", side=HOME)
    undated = Item("Tasks", "A task", "", "/y/", side=HOME)
    items = [review, setup, undated]
    assert sorted(items, key=priority)[-1] is review
    steps = zones.this_week(w["owner"], items, side=HOME)
    assert steps.rows[-1].item is review
    assert zones.owner_banner(steps)["row"].item is undated
    assert zones.owner_banner(zones.this_week(w["owner"], [review, setup], side=HOME))["checklist"]
    assert zones.owner_banner(zones.this_week(w["owner"], [review], side=HOME))["texts"]


@pytest.mark.parametrize(
    "side,query",
    [("home", "?side=home"), ("all", "?side=all"), ("", ""), ("https://x.example", "")],
)
def test_dismiss_keeps_the_side_of_my_items(side, query, client, w, fake, sms_on):
    """SIR-805; anything but the page's own sides is ignored."""
    client.force_login(w["board"])
    if query:
        page = client.get(reverse("my_items") + query).content.decode()
        assert f'name="side" value="{side}"' in page
    response = client.post(DISMISS, {"from": "my_items", "side": side})
    assert response["Location"] == reverse("my_items") + query


def test_urgent_texts_from_the_setup_steps_are_not_a_review(w, fake, sms_on):
    """The setup steps offer urgent texts alone: the other kinds are still to choose."""
    _opt_in(w["owner"], NUMBER, fake)
    assert _asked(w["owner"])


def test_saving_the_choices_settles_it(client, w, fake, sms_on):
    _opt_in(w["owner"], NUMBER, fake)
    client.force_login(w["owner"])
    client.post(reverse("sms_choices"), {"urgent": "on"})  # nothing changed: still a review
    assert not _asked(w["owner"])


def test_confirming_a_number_on_my_profile_settles_it(client, w, fake, sms_on):
    sms.start_verification(user=w["owner"], number=NUMBER)
    client.force_login(w["owner"])
    client.post(reverse("sms_verify"), {"code": "000000x"})
    assert _asked(w["owner"])  # a wrong code is not a review
    client.post(reverse("sms_verify"), {"code": fake.code_for(sms.normalize_number(NUMBER))})
    assert not _asked(w["owner"])


def test_replying_stop_settles_it(w, fake, sms_on):
    _opt_in(w["owner"], NUMBER, fake)
    community.stop_sms(number=sms.normalize_number(NUMBER))
    assert not _asked(w["owner"])
    assert _asked(w["other"])


def test_no_thanks_on_getting_started_is_the_same_answer(w, fake, sms_on):
    checklist.act(w["owner"], "dismiss_texts")
    assert not _asked(w["owner"])
    # And the other way around: Dismiss also settles the Getting started step.
    checklist.dismiss_texts(w["other"])
    step = next(s for s in checklist.steps(w["other"]) if s.key == "texts")
    assert step.done


def test_a_home_bought_later_does_not_bring_it_back(w, fake, sms_on):
    from community.models import Ownership

    checklist.dismiss_texts(w["owner"])
    with system_access("t"):
        person = community.Person.objects.get(user=w["owner"])
        Ownership.objects.create(lot=LotFactory(), person=person, start_date=timezone.localdate())
    assert not _asked(w["owner"])
