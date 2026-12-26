"""A hearing or decision email the mail service did not take is sent again (issue #765): only to
the owner still without it, and only while the step stands."""

import datetime
from unittest import mock

import pytest
from django.core import mail
from django.core.mail.backends.locmem import EmailBackend
from django.utils import timezone

from comms import tasks
from compliance import services
from compliance.models import Violation
from compliance.tests.test_hearings_1225 import W, w  # noqa: F401
from core.email import EmailUnavailable
from core.scoping import system_access

pytestmark = pytest.mark.django_db
ONE, TWO = "owner.one@example.com", "owner.two@example.com"


@pytest.fixture(autouse=True)
def at_once(settings):
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_REDIRECT_ALL_TO = ""
    with mock.patch("django.db.transaction.on_commit", lambda fn, *a, **k: fn()):
        yield


@pytest.fixture
def refuse():
    bad, real = set(), EmailBackend.send_messages

    def send(self, messages):
        if any(set(m.recipients()) & bad for m in messages):
            raise OSError("down")
        return real(self, messages)

    with mock.patch.object(EmailBackend, "send_messages", send):
        yield bad


@pytest.fixture
def later():
    """The jobs left for the worker, by their arguments."""
    jobs = []
    job = mock.Mock(defer=lambda **kw: jobs.append(kw))
    with mock.patch.object(tasks.send_violation_email, "configure", lambda **kw: job):
        yield jobs


def _hearing(w):  # noqa: F811
    v = W.apply(w["v"], "send_notice", actor=w["board"])
    mail.outbox.clear()
    return W.apply(v, "schedule_hearing", actor=w["board"], note="Mar 9, 7 PM, clubhouse")


def _to():
    return sorted(a for m in mail.outbox for a in m.to if a in (ONE, TWO))


def test_only_the_owner_without_the_hearing_email_gets_it_again(w, refuse, later):  # noqa: F811
    refuse.add(ONE)
    v = _hearing(w)
    assert _to() == [TWO] and [j["violation_id"] for j in later] == [v.pk]
    with pytest.raises(EmailUnavailable):  # still down: the worker tries again later
        tasks.send_violation_email(**later[0])
    refuse.clear()
    tasks.send_violation_email(**later[0])
    tasks.send_violation_email(**later[0])  # everyone has it now
    assert _to() == [ONE, TWO]


def test_a_hearing_that_was_decided_meanwhile_is_not_announced(w, refuse, later):  # noqa: F811
    refuse |= {ONE, TWO}
    v = _hearing(w)
    refuse.clear()
    W.apply(v, "uphold", actor=w["board"], note="Upheld after the hearing")
    mail.outbox.clear()
    tasks.send_violation_email(**later[0])
    assert _to() == []


def test_when_every_email_went_nothing_is_left_for_later(w, refuse, later):  # noqa: F811
    _hearing(w)
    assert _to() == [ONE, TWO] and later == []


def test_a_violation_that_is_gone_or_reopened_is_told_nothing(w):  # noqa: F811
    since = timezone.now() - datetime.timedelta(minutes=5)
    assert services.email_owners(999_999, "hearing", since, again=True) == 0
    with system_access("t"):
        assert Violation.objects.get(pk=w["v"].pk).state == "open"
    assert services.email_owners(w["v"].pk, "decision", since, again=True) == 0
    assert _to() == []
