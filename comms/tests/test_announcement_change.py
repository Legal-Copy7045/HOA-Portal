"""A published announcement can be corrected or taken down, never changed (issue 698), and the
words about who approves a notice follow today's approval rule. Fictional data only."""

from __future__ import annotations

from unittest import mock

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from comms import owner_comms, services, tasks
from comms.models import Announcement, AnnouncementChange, Audience
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.models import FeatureSetting

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    board = make_member(board=True)
    return {
        "board": board,
        "owner": make_member(lots=[LotFactory()]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "news": services.publish_announcement(
            title="Pool opens May 1", body="Come along.", actor=board
        ),
    }


def _page(client, user, name, *args):
    client.force_login(user)
    return client.get(reverse(name, args=args))


def test_a_correction_is_a_new_announcement_the_old_one_links_to(client, w):
    client.force_login(w["board"])
    page = client.get(reverse("announcement_detail", args=[w["news"].pk])).content.decode()
    assert "Correction: Pool opens May 1" in page and "Take down" in page
    client.post(
        reverse("announcement_correct", args=[w["news"].pk]),
        {"title": "Correction: Pool opens May 8", "body": "A week later."},
    )
    new = Announcement.objects.get(title="Correction: Pool opens May 8")
    old = _page(client, w["owner"], "announcement_detail", w["news"].pk).content.decode()
    assert "This has been corrected." in old and f"/announcements/{new.pk}/" in old
    assert "Pool opens May 1" in old and "Post a correction" not in old
    # The dashboard shows the correction only.
    assert [a.pk for a, _read in services.dashboard_news(w["owner"])] == [new.pk]
    assert AuditEvent.objects.filter(action="announcement.corrected").count() == 1
    with pytest.raises(services.CommsError, match="already has a correction"):
        services.correct_announcement(w["news"], title="x", body="y", actor=w["board"])


def test_taken_down_leaves_owners_and_stays_with_the_board(client, w):
    client.force_login(w["board"])
    url = reverse("announcement_take_down", args=[w["news"].pk])
    client.post(url, {"action": "take_down"})
    assert _page(client, w["owner"], "announcement_detail", w["news"].pk).status_code == 404
    assert "Pool opens" not in _page(client, w["owner"], "announcements").content.decode()
    assert services.dashboard_news(w["owner"]) == services.dashboard_news(w["board"]) == []
    board = _page(client, w["board"], "announcement_detail", w["news"].pk).content.decode()
    assert "Taken down: owners don&#x27;t see it" in board or "Taken down" in board
    client.post(url, {"action": "take_down"})  # pressed twice: one record
    assert AnnouncementChange.objects.count() == 1
    client.post(url, {"action": "put_back"})
    assert _page(client, w["owner"], "announcement_detail", w["news"].pk).status_code == 200
    actions = set(AuditEvent.objects.values_list("action", flat=True))
    assert {"announcement.taken_down", "announcement.put_back"} <= actions


def test_nothing_is_emailed_after_it_was_taken_down(w, mailoutbox):
    services.set_taken_down(w["news"], down=True, actor=w["board"])
    mailoutbox.clear()
    assert tasks.email_announcement(w["news"].pk) == 0 and not mailoutbox


@pytest.mark.parametrize("who", ["owner", "auditor"])
def test_only_who_publishes_can_correct_or_take_down(client, w, who):
    page = _page(client, w[who], "announcement_detail", w["news"].pk).content.decode()
    assert "Take down" not in page and "Post a correction" not in page
    for name in ("announcement_correct", "announcement_take_down"):
        response = client.post(reverse(name, args=[w["news"].pk]), {"title": "x", "body": "y"})
        assert response.status_code == 403
    with pytest.raises(PermissionDenied):
        services.set_taken_down(w["news"], down=True, actor=w[who])
    assert not AnnouncementChange.objects.exists()


def test_a_board_only_correction_stays_with_the_board(client, w):
    news = services.publish_announcement(
        title="Board memo", body="x", audience=Audience.BOARD, actor=w["board"]
    )
    new = services.correct_announcement(news, title="Memo 2", body="y", actor=w["board"])
    assert new.audience == Audience.BOARD
    assert _page(client, w["owner"], "announcement_detail", new.pk).status_code == 404


def test_changes_are_append_only(w):
    services.set_taken_down(w["news"], down=True, actor=w["board"])
    row = AnnouncementChange.objects.get()
    row.taken_down = False
    with pytest.raises(AppendOnlyError):
        row.save()
    with pytest.raises(AppendOnlyError):
        row.delete()


@pytest.mark.parametrize(
    ("need", "second", "words"),
    [
        (1, True, "Another board member approves it"),
        (2, True, "Two other board members approve it"),
        (1, False, "A board member (the one who wrote it too) sends it"),
    ],
)
def test_who_approves_a_notice_follows_the_rule(monkeypatch, need, second, words):
    from core import approval_rules

    monkeypatch.setattr(approval_rules, "approvals_needed", lambda rule: need)
    monkeypatch.setattr(approval_rules, "needs_second", lambda rule: second)
    assert owner_comms.approvers_line() == words


def test_a_correction_taken_down_leaves_the_first_open_to_a_new_one(client, w):
    wrong = services.correct_announcement(w["news"], title="May 9", body="x", actor=w["board"])
    services.set_taken_down(wrong, down=True, actor=w["board"])
    page = _page(client, w["owner"], "announcement_detail", w["news"].pk).content.decode()
    assert "This has been corrected" not in page
    services.correct_announcement(w["news"], title="May 8", body="x", actor=w["board"])
    page = _page(client, w["owner"], "announcement_detail", w["news"].pk).content.decode()
    assert "This has been corrected" in page


def test_a_correction_taken_down_after_its_own_correction_never_brings_the_first_back(client, w):
    second = services.correct_announcement(w["news"], title="May 9", body="x", actor=w["board"])
    third = services.correct_announcement(second, title="May 8", body="x", actor=w["board"])
    client.force_login(w["board"])
    said = client.post(
        reverse("announcement_take_down", args=[second.pk]), {"action": "take_down"}, follow=True
    ).content.decode()
    assert "is shown again" not in said
    assert [a.pk for a, _read in services.dashboard_news(w["owner"])] == [third.pk]
    page = _page(client, w["owner"], "announcement_detail", w["news"].pk).content.decode()
    assert "This has been corrected." in page and f"/announcements/{third.pk}/" in page
    # A fourth, with the two between taken down, still corrects the first.
    fourth = services.correct_announcement(third, title="May 7", body="x", actor=w["board"])
    services.set_taken_down(third, down=True, actor=w["board"])
    assert [a.pk for a, _read in services.dashboard_news(w["owner"])] == [fourth.pk]
    third = fourth
    # With the last one down too, nothing corrects the first: the board is told it shows again.
    client.force_login(w["board"])
    said = client.post(
        reverse("announcement_take_down", args=[third.pk]), {"action": "take_down"}, follow=True
    ).content.decode()
    assert "The announcement it corrected is shown again" in said
    assert (
        "This has been corrected."
        not in _page(client, w["owner"], "announcement_detail", w["news"].pk).content.decode()
    )


def test_the_board_is_told_when_the_first_one_shows_again(client, w):
    wrong = services.correct_announcement(w["news"], title="May 9", body="x", actor=w["board"])
    client.force_login(w["board"])
    said = client.post(
        reverse("announcement_take_down", args=[wrong.pk]), {"action": "take_down"}, follow=True
    ).content.decode()
    assert "The announcement it corrected is shown again" in said


def test_an_email_kept_by_the_message_hold_says_the_announcement_changed(w):
    from django.utils import timezone

    from comms.mailhold_release import _source_changed

    source = f"{tasks.ANNOUNCEMENT_ABOUT}:{w['news'].pk}"
    assert _source_changed(source, timezone.now()) == ""
    services.set_taken_down(w["news"], down=True, actor=w["board"])
    assert "taken down or corrected" in _source_changed(source, timezone.now())


def test_a_kept_email_of_a_mailed_announcement_says_so_too(w):
    from django.utils import timezone

    from comms.mailhold_release import _source_changed
    from comms.models import CommunicationKind, OwnerCommunication
    from core.scoping import system_access

    with system_access("t"):
        comm = OwnerCommunication.objects.create(
            kind=CommunicationKind.ANNOUNCEMENT,
            subject="Pool",
            body="x",
            notice_date=timezone.localdate(),
        )
    both = services.publish_announcement(
        title="Pool", body="x", actor=w["board"], communication=comm
    )
    assert _source_changed(f"owner_comm:{comm.pk}", timezone.now()) == ""
    services.set_taken_down(both, down=True, actor=w["board"])
    assert "taken down" in _source_changed(f"owner_comm:{comm.pk}", timezone.now())


@pytest.mark.parametrize("change", ["taken down", "corrected", "none"])
def test_waiting_emails_of_a_mailed_announcement_stop_when_it_changes(client, w, change):
    from django.utils import timezone

    from comms import background_kinds, owner_comms
    from comms.models import CommunicationKind, OwnerCommunication
    from core.models import BackgroundRun
    from core.scoping import system_access

    with system_access("t"):
        comm = OwnerCommunication.objects.create(
            kind=CommunicationKind.ANNOUNCEMENT,
            subject="Pool",
            body="x",
            notice_date=timezone.localdate(),
        )
    both = services.publish_announcement(
        title="Pool", body="x", actor=w["board"], communication=comm
    )
    if change == "taken down":
        services.set_taken_down(both, down=True, actor=w["board"])
    elif change == "corrected":
        services.correct_announcement(both, title="Pool", body="May 8", actor=w["board"])
    stopped = change != "none"
    assert owner_comms.withdrawn(comm) is stopped
    if not stopped:
        return
    # One of three had been emailed; the other two are shown as not emailed.
    run = BackgroundRun.objects.create(
        kind=owner_comms.RUN,
        key=f"{owner_comms.RUN}:{comm.pk}",
        params={"communication_id": comm.pk},
        state=BackgroundRun.State.RUNNING,
        done=1,
        total=3,
    )
    with (
        mock.patch.object(owner_comms, "release_of", lambda c: object()),
        mock.patch.object(owner_comms, "email_people", lambda c: [1, 2, 3]),
        mock.patch.object(owner_comms, "email_text", lambda c: ("Pool", "x")),
        mock.patch.object(owner_comms, "paper_instead") as paper,
    ):
        words, _url = background_kinds.owner_communication(run, None)
    assert "1 owner(s) had been emailed, 2 were not" in words and not paper.called
    run.refresh_from_db()
    assert run.params["stopped"] == [2, 3]
    # Once stopped they don't go, also in the moment before the run has ended (#810).
    assert owner_comms.emails_left(comm) == "stopped"
    BackgroundRun.objects.filter(pk=run.pk).update(state=BackgroundRun.State.DONE)
    assert owner_comms.emails_left(comm) == "stopped"
    if change == "taken down":
        client.force_login(w["board"])
        page = client.post(
            reverse("announcement_take_down", args=[both.pk]), {"action": "put_back"}, follow=True
        ).content.decode()
        assert "Some of its emails were stopped" in page


def test_a_kept_message_says_its_notice_was_withdrawn_or_its_mailing_closed(w):
    """Both are board-only records: read without that access they raise, and the warning
    stayed silent."""
    from django.utils import timezone

    from comms.mailhold_release import _source_changed
    from comms.models import (
        CommunicationDecision,
        CommunicationDecisionKind,
        CommunicationKind,
        Mailing,
        MailingAudience,
        MailingEvent,
        MailingEventKind,
        MailingKind,
        OwnerCommunication,
    )
    from core.scoping import system_access

    held_at = timezone.now()
    today = timezone.localdate()
    with system_access("t"):
        comm = OwnerCommunication.objects.create(
            kind=CommunicationKind.values[0], subject="Pool", body="x", notice_date=today
        )
        mailing = Mailing.objects.create(
            kind=MailingKind.values[0],
            subject="Pool",
            body="x",
            audience=MailingAudience.values[0],
            homes_count=1,
            letters_count=1,
            letter_date=today,
        )
    assert _source_changed(f"owner_comm:{comm.pk}", held_at) == ""
    assert _source_changed(f"mailing:{mailing.pk}", held_at) == ""
    assert _source_changed(f"mailing:{mailing.pk + 1}", held_at) == "Its mailing is gone."
    with system_access("t"):
        CommunicationDecision.objects.create(
            communication=comm, kind=CommunicationDecisionKind.WITHDRAW, decided_by=w["board"]
        )
        MailingEvent.objects.create(
            mailing=mailing, kind=MailingEventKind.DISCARDED, recorded_by=w["board"]
        )
    assert "withdrawn or canceled" in _source_changed(f"owner_comm:{comm.pk}", held_at)
    assert "marked as mailed or not sent" in _source_changed(f"mailing:{mailing.pk}", held_at)


def test_an_urgent_text_linking_to_a_taken_down_announcement_is_not_sent(client, w, monkeypatch):
    from comms import sms
    from comms.models import UrgentNotice

    sent = []
    provider = type(
        "P",
        (),
        {
            "send": lambda self, to, body: sent.append(to) or sms.SendResult(ok=True),
            "available": lambda self: True,
        },
    )
    monkeypatch.setattr(sms, "provider", provider)
    monkeypatch.setattr("community.services.sms_recipients", lambda: ["+12155550123"])

    def notice(link):
        return UrgentNotice.objects.create(
            message="Pool closed", link_path=sms.link_path(link), sent_by=w["board"], recipients=1
        )

    linked, plain = notice(f"announcement:{w['news'].pk}"), notice("home")
    typo = services.publish_announcement(title="Water of", body="Tonight.", actor=w["board"])
    corrected = notice(f"announcement:{typo.pk}")
    services.correct_announcement(typo, title="Water off", body="Tonight.", actor=w["board"])
    services.set_taken_down(w["news"], down=True, actor=w["board"])
    assert sms.deliver_urgent_notice(linked.pk)["sent"] == 0 and sent == []
    linked.refresh_from_db()
    assert linked.finished_at is not None
    FeatureSetting.objects.create(key="sms", enabled=True)
    client.force_login(w["board"])
    page = client.get(reverse("urgent_notice")).content.decode()
    assert page.count("not sent: its announcement was taken down first") == 1
    assert sms.deliver_urgent_notice(plain.pk)["sent"] == 1  # an ordinary page still goes
    # A corrected one still opens and names its correction: the urgent text goes.
    assert sms.deliver_urgent_notice(corrected.pk)["sent"] == 1


def test_correcting_or_taking_down_a_mailed_one_says_what_still_goes_out(client, w):
    from django.utils import timezone

    from comms.models import CommunicationKind, OwnerCommunication
    from core.scoping import system_access

    client.force_login(w["board"])
    for name, data in (
        ("announcement_correct", {"title": "Pool", "body": "May 8"}),
        ("announcement_take_down", {"action": "take_down"}),
    ):
        with system_access("t"):
            comm = OwnerCommunication.objects.create(
                kind=CommunicationKind.ANNOUNCEMENT,
                subject="Pool",
                body="x",
                notice_date=timezone.localdate(),
            )
        mailed = services.publish_announcement(
            title="Pool", body="x", actor=w["board"], communication=comm
        )
        page = client.post(reverse(name, args=[mailed.pk]), data, follow=True).content.decode()
        assert "letters waiting on Paper mail" in page and "not sent yet are stopped" in page
        plain = services.publish_announcement(title="Pool", body="x", actor=w["board"])
        page = client.post(reverse(name, args=[plain.pk]), data, follow=True).content.decode()
        assert "letters waiting on Paper mail" not in page
