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
from community.tests.factories import LotFactory, make_member
from core import policy
from core.models import FeatureSetting
from core.my_items import TEXTS_KIND, items_for
from core.scoping import system_access

pytestmark = pytest.mark.django_db
TITLE = "Review your text message settings"
NUMBER = "215-555-0123"
DISMISS = reverse("texts_todo_dismiss")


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


def test_board_dashboard_offers_dismiss(client, w, fake, sms_on):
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


def test_it_waits_until_after_the_setup_visit(w, fake, sms_on):
    from community import owner_setup as wiz
    from community.models import OwnerSetupProgress

    owner = w["owner"]
    for step in (wiz.HOME, wiz.REACH, wiz.PAY, wiz.HELPER, wiz.DONE):
        wiz.mark(owner, step)
    assert not _asked(owner)
    with system_access("t"):
        OwnerSetupProgress.objects.filter(person__user=owner).update(
            finished_at=timezone.now() - datetime.timedelta(hours=checklist.HOLD_HOURS, minutes=1)
        )
    assert _asked(owner)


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
