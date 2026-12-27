"""The days to fix a violation count from the day the notice's letter goes out, not from
the day it is recorded (#400 F002, owner 2026-12-26). Fictional data only."""

from __future__ import annotations

import base64
import datetime
from importlib import import_module

import pytest
from django.apps import apps
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import document_send, papermail
from comms.tests.test_document_send import _mailing, w  # noqa: F401
from community import services as community
from community.models import ContactProfile, Person
from community.tests.factories import make_member
from compliance import services
from compliance.models import Violation
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text

pytestmark = pytest.mark.django_db
D = datetime.date
RECORDED, SENT = D(2027, 3, 1), D(2027, 3, 5)


def _go(time_machine, day: D) -> None:
    time_machine.move_to(datetime.datetime(day.year, day.month, day.day, 17, tzinfo=datetime.UTC))


@pytest.fixture
def v(w, time_machine):  # noqa: F811
    """A notice recorded on March 1 with 14 days to fix it; today is March 5."""
    community.set_rule(key="violation.cure_days", value="14", citation="Rules §2", actor=SYSTEM)
    _go(time_machine, RECORDED)
    v = services.report(lot=w["lot"], category="trash", description="Bins", actor=w["manager"])
    v = services.VIOLATION.apply(v, "send_notice", actor=w["manager"])
    assert (v.sent_on, v.cure_by, v.notice_on) == (None, D(2027, 3, 15), RECORDED)
    _go(time_machine, SENT)
    return v


def _fresh(v):
    with system_access("t"):
        return Violation.objects.get(pk=v.pk)


def _words(data: bytes) -> str:
    return " ".join(pdf_text(data).split())


def _email(v, actor):
    return document_send.send("violation_notice", str(v.pk), channel="email", actor=actor)


def test_the_days_start_when_the_letter_is_emailed(w, v, mailoutbox, time_machine):  # noqa: F811
    _email(v, w["board"])
    now = _fresh(v)
    assert (now.sent_on, now.cure_by, now.notice_on) == (SENT, D(2027, 3, 19), SENT)
    text = _words(mailoutbox[-1].attachments[0][1])
    assert "March 5, 2027" in text and "correct this by March 19, 2027 (14 days, Rules §2)" in text
    event = AuditEvent.objects.get(action="violation.notice_went_out")
    assert event.actor_id == w["board"].pk
    assert event.metadata == {
        "lot_id": w["lot"].pk,
        "sent_on": "2027-03-05",
        "cure_by": "2027-03-19",
    }
    # A second copy, and the letter printed again, keep the first one's date.
    _go(time_machine, D(2027, 3, 11))
    _email(v, w["board"])
    assert _fresh(v).cure_by == D(2027, 3, 19)
    assert "by March 19, 2027" in _words(services.notice_letter(_fresh(v)))
    assert AuditEvent.objects.filter(action="violation.notice_went_out").count() == 1


def test_on_paper_they_start_when_it_is_mailed_not_when_it_is_prepared(w, v):  # noqa: F811
    sent = document_send.send("violation_notice", str(v.pk), channel="mail", actor=w["board"])
    mailing = _mailing(sent["mailing_id"])
    assert _fresh(v).sent_on is None
    data, _pages = papermail.letters_pdf(mailing, duplex=False)
    assert "by March 19, 2027" in _words(data)
    papermail.record_mailed(mailing, mailed_on=SENT, actor=w["board"])
    assert (_fresh(v).sent_on, _fresh(v).cure_by) == (SENT, D(2027, 3, 19))


def test_a_mailing_closed_as_not_sent_starts_nothing(w, v):  # noqa: F811
    sent = document_send.send("violation_notice", str(v.pk), channel="mail", actor=w["board"])
    papermail.record_mailed(
        _mailing(sent["mailing_id"]), mailed_on=None, discard=True, actor=w["board"]
    )
    assert (_fresh(v).sent_on, _fresh(v).cure_by) == (None, D(2027, 3, 15))


def test_a_download_shows_the_date_on_the_page(w, v, client):  # noqa: F811
    """Handed over by hand: the letter and the record name the same day."""
    client.force_login(w["board"])
    got = client.get(reverse("violation_letter", args=[v.pk]))
    assert "by March 15, 2027" in _words(got.content)
    assert _fresh(v).sent_on is None
    page = client.get(reverse("violation_detail", args=[v.pk])).content.decode()
    assert 'data-testid="notice-not-sent"' in page
    client.force_login(w["emma"])
    page = client.get(reverse("violation_detail", args=[v.pk])).content.decode()
    assert 'data-testid="notice-not-sent"' not in page and "Mar 15, 2027" in page


def test_a_letter_sent_after_the_decision_starts_nothing(w, v):  # noqa: F811
    services.VIOLATION.apply(v, "dismiss", actor=w["board"], note="Fixed")
    _email(v, w["board"])
    assert (_fresh(v).sent_on, _fresh(v).cure_by) == (None, D(2027, 3, 15))


def test_the_hearing_letter_names_the_day_the_notice_went_out(w, v):  # noqa: F811
    _email(v, w["board"])
    now = services.VIOLATION.apply(_fresh(v), "schedule_hearing", actor=w["board"], note="Mar 30")
    text = _words(services.notice_letter(now, "hearing"))
    assert "violation notice of March 5, 2027" in text


def test_the_buyers_notice_counts_its_own_days(w, v, time_machine):  # noqa: F811
    _email(v, w["board"])
    buyer = make_member()
    with system_access("t"):
        person = Person.objects.get(user=buyer)
    _go(time_machine, D(2027, 3, 8))
    community.transfer_lot(
        lot=w["lot"], new_owners=[person], transfer_date=D(2027, 3, 8), actor=SYSTEM
    )
    now = _fresh(v)
    assert (now.state, now.sent_on, now.cure_by) == ("open", None, None)
    now = services.VIOLATION.apply(now, "send_notice", actor=w["board"])
    _go(time_machine, D(2027, 3, 10))
    _email(now, w["board"])
    assert (_fresh(v).sent_on, _fresh(v).cure_by) == (D(2027, 3, 10), D(2027, 3, 24))


def test_only_who_may_send_it_starts_the_days(w, v):  # noqa: F811
    for user in (w["other"], w["emma"]):  # another home's owner, and the home's own
        with pytest.raises((Http404, PermissionError, document_send.PermissionDenied)):
            _email(v, user)
    mine = make_member(board=True, lots=[w["lot"]])  # their own matter
    with pytest.raises(document_send.SendError, match="own matter"):
        _email(v, mine)
    assert _fresh(v).sent_on is None


def test_notices_from_before_keep_their_days(w, v):  # noqa: F811
    """The update marks them as gone out on the day they were recorded."""
    with system_access("t"):
        import_module("compliance.migrations.0005_violation_sent_on").already_sent(apps, None)
    assert (_fresh(v).sent_on, _fresh(v).cure_by) == (RECORDED, D(2027, 3, 15))
    _email(v, w["board"])
    assert _fresh(v).cure_by == D(2027, 3, 15)
    assert timezone.localdate() == SENT


def test_the_sellers_letter_never_starts_the_buyers_days(w, v, time_machine):  # noqa: F811
    """A mailing made before the present notice was the earlier one's."""
    sent = document_send.send("violation_notice", str(v.pk), channel="mail", actor=w["board"])
    buyer = make_member()
    with system_access("t"):
        person = Person.objects.get(user=buyer)
    _go(time_machine, D(2027, 3, 8))
    community.transfer_lot(
        lot=w["lot"], new_owners=[person], transfer_date=D(2027, 3, 8), actor=SYSTEM
    )
    now = services.VIOLATION.apply(_fresh(v), "send_notice", actor=w["board"])
    papermail.record_mailed(_mailing(sent["mailing_id"]), mailed_on=D(2027, 3, 8), actor=w["board"])
    assert _fresh(v).sent_on is None
    _go(time_machine, D(2027, 3, 20))
    _email(now, w["board"])
    assert (_fresh(v).sent_on, _fresh(v).cure_by) == (D(2027, 3, 20), D(2027, 4, 3))


def test_an_email_the_portal_holds_back_starts_nothing(w, v, monkeypatch):  # noqa: F811
    from django.core.mail import EmailMessage

    from comms import mailhold

    monkeypatch.setattr(EmailMessage, "send", lambda self, *a, **k: 0)
    monkeypatch.setattr(mailhold, "held_on_purpose", lambda address: True)
    result = _email(v, w["board"])
    assert (result["emailed"], result["email_failed"], result["email_held"]) == (0, 0, 1)
    assert "emailed to 0 people; 1 email(s) held back" in document_send.result_message(result)
    assert (_fresh(v).sent_on, _fresh(v).cure_by) == (None, D(2027, 3, 15))
    monkeypatch.setattr(mailhold, "held_on_purpose", lambda address: False)
    assert _email(v, w["board"])["email_failed"] == 1  # nothing took it: not sent either
    assert _fresh(v).sent_on is None


def _held(v, data=b"old"):
    return {
        "about": f"document.violation_notice:{v.pk}",
        "attachments": [
            {
                "name": "violation-notice.pdf",
                "data": base64.b64encode(data).decode(),
                "mimetype": "application/pdf",
            }
        ],
    }


def test_a_held_letter_starts_the_days_when_it_is_released(w, v, time_machine):  # noqa: F811
    """SIR-701: the pre-launch hold lets it go later; that day counts, and it says so."""
    content, held_at = _held(v), timezone.now()
    _go(time_machine, D(2027, 3, 9))
    assert document_send.release_held(content, held_at)
    assert (_fresh(v).sent_on, _fresh(v).cure_by) == (D(2027, 3, 9), D(2027, 3, 23))
    letter = _words(base64.b64decode(content["attachments"][0]["data"]))
    assert "correct this by March 23, 2027" in letter
    for about in ("document.violation_notice:999999", f"arc_decision:{v.pk}", ""):
        assert not document_send.release_held({"about": about}, held_at)


@pytest.mark.parametrize("taken", [True, False])
def test_a_released_letter_counts_only_when_it_goes(w, v, monkeypatch, taken):  # noqa: F811
    from types import SimpleNamespace

    from comms import mailhold_release

    monkeypatch.setattr(mailhold_release, "_send_email", lambda content: taken)
    now = timezone.now()
    held, release = SimpleNamespace(held_at=now), SimpleNamespace(decided_at=now)
    assert mailhold_release._send_document(release, held, _held(v)) == taken
    assert _fresh(v).sent_on == (SENT if taken else None)


def test_a_held_letter_from_before_a_newer_notice_is_not_sent(w, v):  # noqa: F811
    before = _fresh(v).noticed_at - datetime.timedelta(minutes=1)
    with pytest.raises(document_send.Outdated):
        document_send.release_held(_held(v), before)
    with system_access("t"):  # sold, and the buyer has no notice yet
        Violation.objects.filter(pk=v.pk).update(state="open")
    with pytest.raises(document_send.Outdated):
        document_send.release_held(_held(v), timezone.now())
    assert _fresh(v).sent_on is None


def test_a_refused_letter_stays_on_the_list_of_failed_email(w, v, monkeypatch):  # noqa: F811
    """What the sending records is kept when the letter's own record is not."""
    from types import SimpleNamespace

    from comms import mailhold_release

    def refused(content):
        ContactProfile.objects.filter(person__user=w["emma"]).update(mail_city="Refused")
        raise RuntimeError("refused")

    monkeypatch.setattr(mailhold_release, "_send_email", refused)
    now = timezone.now()
    held, release = SimpleNamespace(held_at=now), SimpleNamespace(decided_at=now)
    with system_access("t"), pytest.raises(RuntimeError):
        mailhold_release._send_document(release, held, _held(v))
    with system_access("t"):
        assert ContactProfile.objects.filter(mail_city="Refused").count() == 1
    assert _fresh(v).sent_on is None


@pytest.mark.parametrize("days", [0, 30])
def test_a_letter_that_cannot_be_recorded_is_never_sent(w, v, monkeypatch, days):  # noqa: F811
    """Tried again for some days, then given up: never sent with its old dates."""
    from types import SimpleNamespace

    from comms import mailhold_release

    def broken(*args, **kwargs):
        raise RuntimeError("the record can't be saved")

    sent = []
    monkeypatch.setattr(services, "notice_went_out", broken)
    monkeypatch.setattr(mailhold_release, "_send_email", sent.append)
    now = timezone.now()
    release = SimpleNamespace(decided_at=now - datetime.timedelta(days=days))
    with pytest.raises(RuntimeError if days else mailhold_release.NotNow):
        mailhold_release._send_document(release, SimpleNamespace(held_at=now), _held(v))
    assert sent == [] and _fresh(v).sent_on is None


def test_a_letter_that_went_is_never_called_not_sent(w, v, monkeypatch):  # noqa: F811
    """Recording it failed only after the email went: it isn't put on paper as well."""
    from types import SimpleNamespace

    from comms import mailhold_release

    calls = []

    def second_time(content, held_at):
        calls.append(held_at)
        if len(calls) > 1:
            raise RuntimeError("the record can't be saved")
        return True

    monkeypatch.setattr(document_send, "release_held", second_time)
    monkeypatch.setattr(mailhold_release, "_send_email", lambda content: True)
    now = timezone.now()
    held, release = SimpleNamespace(held_at=now), SimpleNamespace(decided_at=now)
    assert mailhold_release._send_document(release, held, _held(v)) and len(calls) == 2
