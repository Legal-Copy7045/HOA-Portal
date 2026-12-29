"""Violation hearings and decisions (issue #682): the owner is told, an answer keeps the
hearing, and each letter keeps its own day and words."""

import datetime
import re

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from comms import document_send
from community import services as community
from community.models import Account, ContactProfile, Person, Role
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from compliance import services
from compliance.models import Violation
from core import my_items
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from core.workflow import WorkflowError
from ledger import yearly_summary

pytestmark = pytest.mark.django_db
W = services.VIOLATION


@pytest.fixture
def w():
    lot = LotFactory()
    board = make_member(board=True)
    community.set_rule(key="violation.cure_days", value="14", citation="Rules §2", actor=SYSTEM)
    community.set_rule(
        key="violation.hearing_notice_days", value="10", citation="Rules §3", actor=SYSTEM
    )
    own = make_member(lots=[lot], email="owner.one@example.com")
    co = make_member(lots=[lot], email="owner.two@example.com")
    v = services.report(lot=lot, category="trash", description="Bins at curb", actor=board)
    return {"lot": lot, "board": board, "own": own, "co": co, "v": v}


def _notice_to_the_buyer(v, w):
    """A sale puts the notice back to Reported (#706): the board sends the buyer their own."""
    v.refresh_from_db()
    assert v.state == "open"
    return W.apply(v, "send_notice", actor=w["board"])


def _items(user):
    return [i for i in my_items.items_for(user) if i.title.startswith("Notice:")]


def test_answering_after_a_hearing_is_set_keeps_the_hearing(w):
    v = W.apply(w["v"], "send_notice", actor=w["board"])
    v = W.apply(v, "schedule_hearing", actor=w["board"], note="Mar 9, 7 PM, clubhouse")
    services.respond(v, text="I will be there", actor=w["own"])
    v.refresh_from_db()
    assert v.state == "hearing"


def test_after_the_answer_the_co_owner_still_sees_the_hearing(w):
    v = W.apply(w["v"], "send_notice", actor=w["board"])
    v = W.apply(v, "schedule_hearing", actor=w["board"], note="Mar 9, 7 PM, clubhouse")
    assert [i.detail for i in _items(w["co"])] == ["A hearing is scheduled: see the notice"]
    services.respond(v, text="I will be there", actor=w["own"])
    assert _items(w["co"]), "the hearing dropped off the co-owner's list"


def test_the_owner_is_told_of_the_hearing(w, django_capture_on_commit_callbacks):
    v = W.apply(w["v"], "send_notice", actor=w["board"])
    with django_capture_on_commit_callbacks(execute=True):
        mail.outbox.clear()
        W.apply(v, "schedule_hearing", actor=w["board"], note="Mar 9, 7 PM, clubhouse")
    assert "owner.one@example.com" in {a for m in mail.outbox for a in m.to}


def test_the_owner_is_told_the_decision(w, client, django_capture_on_commit_callbacks):
    v = W.apply(w["v"], "send_notice", actor=w["board"])
    services.respond(v, text="Not mine", actor=w["own"])
    client.force_login(w["board"])
    with django_capture_on_commit_callbacks(execute=True):
        mail.outbox.clear()
        client.post(
            reverse("violation_action", args=[v.pk, "uphold"]), {"note": "Upheld after review"}
        )
    v.refresh_from_db()
    assert v.state == "upheld"
    assert "owner.one@example.com" in {a for m in mail.outbox for a in m.to} or _items(w["own"])


def test_a_notice_downloaded_later_keeps_its_own_days_and_citation(w):
    v = W.apply(w["v"], "send_notice", actor=w["board"])
    community.set_rule(key="violation.cure_days", value="30", citation="Rules §9", actor=SYSTEM)
    text = " ".join(pdf_text(services.notice_letter(v)).split())
    assert "30 days" not in text and "14 days, Rules §2" in text


def test_a_notice_downloaded_later_keeps_its_date(w, time_machine):
    time_machine.move_to(datetime.datetime(2027, 3, 1, 15, tzinfo=datetime.UTC))
    v = W.apply(w["v"], "send_notice", actor=w["board"])
    time_machine.move_to(datetime.datetime(2027, 6, 1, 15, tzinfo=datetime.UTC))
    text = pdf_text(services.notice_letter(v))
    assert "March 1, 2027" in text and "June 1, 2027" not in text


def test_board_member_who_bought_or_sold_the_home_mid_case(w):
    seller = make_member(board=True, lots=[LotFactory()])
    buyer = make_member(board=True)
    with system_access("t"):
        lot = Person.objects.get(user=seller).ownerships.first().lot
    v = services.report(lot=lot, category="trash", description="x", actor=w["board"])
    v = W.apply(v, "send_notice", actor=w["board"])
    with system_access("t"):
        old = timezone.now() - datetime.timedelta(days=20)
        Violation.objects.filter(pk=v.pk).update(created_at=old, noticed_at=old)
        p = Person.objects.get(user=buyer)
    community.transfer_lot(lot=lot, new_owners=[p], transfer_date=days_ago(5), actor=SYSTEM)
    v = _notice_to_the_buyer(v, w)
    for u in (seller, buyer):
        with pytest.raises(WorkflowError):
            W.apply(v, "mark_cured", actor=u)
    with pytest.raises((WorkflowError, PermissionDenied)):
        services.respond(v, text="gone", actor=seller)
    services.respond(v, text="fixing", actor=buyer)


def test_buyer_never_gets_sellers_mailing_address(w):
    v = W.apply(w["v"], "send_notice", actor=w["board"])
    with system_access("t"):
        old = timezone.now() - datetime.timedelta(days=20)
        Violation.objects.filter(pk=v.pk).update(created_at=old, noticed_at=old)
        for u in (w["own"], w["co"]):
            ContactProfile.objects.update_or_create(
                person=Person.objects.get(user=u),
                defaults={
                    "mail_to_home": False,
                    "mail_street": "88 Faraway Road",
                    "mail_city": "Else",
                    "mail_state": "PA",
                    "mail_zip": "19999",
                },
            )
    community.transfer_lot(
        lot=w["lot"], new_owners=[PersonFactory()], transfer_date=days_ago(5), actor=SYSTEM
    )
    v.refresh_from_db()
    assert "Faraway" not in pdf_text(services.notice_letter(v))


def test_manager_never_decides(w):
    m = make_member(roles=[Role.MANAGER])
    v = W.apply(w["v"], "send_notice", actor=m)
    v = W.apply(v, "schedule_hearing", actor=m, note="d")
    for step in ("mark_cured", "uphold", "dismiss"):
        with pytest.raises((WorkflowError, PermissionDenied)):
            W.apply(v, step, actor=m, note="n")


def test_a_second_owner_may_answer_and_a_tenant_not(w):
    v = W.apply(w["v"], "send_notice", actor=w["board"])
    with pytest.raises(WorkflowError):
        services.respond(v, text="x", actor=make_member(lots=[LotFactory()]))
    services.respond(v, text="x", actor=w["co"])


# --- The hearing's date and place, and the letters ------------------------------------------


def _hearing(w, days=20, **kw):
    v = W.apply(w["v"], "send_notice", actor=w["board"])
    at = timezone.now() + datetime.timedelta(days=days)
    return services.schedule_hearing(
        v, at=at, place=kw.pop("place", "Clubhouse"), actor=kw.pop("actor", w["board"]), **kw
    )


def test_a_hearing_needs_the_notice_the_rule_asks_for(w):
    with pytest.raises(services.ComplianceError, match="at least 10 days' notice"):
        _hearing(w, days=9)
    w["v"].refresh_from_db()
    assert w["v"].state == "noticed" and w["v"].hearing_at is None
    for at, place in ((None, "Clubhouse"), (timezone.now() + datetime.timedelta(days=20), " ")):
        with pytest.raises(services.ComplianceError):
            services.schedule_hearing(w["v"], at=at, place=place, actor=w["board"])


def test_the_hearing_form_and_what_the_owner_sees(w, client, django_capture_on_commit_callbacks):
    v = W.apply(w["v"], "send_notice", actor=w["board"])
    client.force_login(w["board"])
    url = reverse("violation_detail", args=[v.pk])
    page = client.get(url).content.decode()
    assert 'data-testid="hearing-form"' in page
    day = timezone.localdate() + datetime.timedelta(days=12)
    with django_capture_on_commit_callbacks(execute=True):
        mail.outbox.clear()
        client.post(
            reverse("violation_action", args=[v.pk, "schedule_hearing"]),
            {"hearing_at": f"{day:%Y-%m-%d}T19:00", "hearing_place": "Clubhouse", "note": ""},
        )
    v.refresh_from_db()
    assert v.state == "hearing" and v.hearing_place == "Clubhouse"
    told = {a: m for m in mail.outbox for a in m.to}
    assert set(told) == {"owner.one@example.com", "owner.two@example.com"}
    assert "Clubhouse" in told["owner.one@example.com"].body
    assert "Clubhouse" in _items(w["own"])[0].detail
    client.force_login(w["own"])
    page = client.get(url).content.decode()
    assert 'data-testid="hearing-set"' in page and "Clubhouse" in page
    assert 'data-testid="hearing-form"' not in page


def test_a_weekly_summary_never_delays_the_hearing(w, django_capture_on_commit_callbacks):
    with system_access("t"):
        ContactProfile.objects.update_or_create(
            person=Person.objects.get(user=w["own"]), defaults={"weekly_digest": True}
        )
    with django_capture_on_commit_callbacks(execute=True):
        mail.outbox.clear()
        _hearing(w)
    assert "owner.one@example.com" in {a for m in mail.outbox for a in m.to}


def test_moving_the_hearing_tells_the_owners_again(w, django_capture_on_commit_callbacks):
    v = _hearing(w)
    with django_capture_on_commit_callbacks(execute=True):
        mail.outbox.clear()
        v = services.schedule_hearing(
            v,
            at=timezone.now() + datetime.timedelta(days=30),
            place="Township building",
            actor=w["board"],
        )
    assert v.hearing_place == "Township building"
    assert "owner.one@example.com" in {a for m in mail.outbox for a in m.to}


def test_the_board_sees_an_answer_and_a_hearing_held(w, time_machine):
    v = _hearing(w)

    def mine():
        return [i.detail for i in my_items.items_for(w["board"]) if i.title.startswith(str(v))]

    assert mine() == []
    services.respond(v, text="I will be there", actor=w["own"])
    assert len(mine()) == 1 and mine()[0].startswith("The owner answered")
    time_machine.move_to(v.hearing_at + datetime.timedelta(hours=2))
    assert mine()[0].endswith("record the board's decision")


def test_an_answer_does_not_restart_the_wait(w):
    v = _hearing(w)
    since = v.state_changed_at
    services.respond(v, text="I will be there", actor=w["own"])
    v.refresh_from_db()
    assert v.state_changed_at == since


def test_the_hearing_and_decision_letters(w, client):
    v = _hearing(w, note="Bring photos if you have any.")
    text = " ".join(pdf_text(services.notice_letter(v, "hearing")).split())
    assert "Bring photos" in text
    assert "Notice of hearing" in text and "Clubhouse" in text
    v = W.apply(v, "uphold", actor=w["board"], note="The bins stayed out all week.")
    text = " ".join(pdf_text(services.notice_letter(v, "decision")).split())
    assert "the board upheld the notice" in text and "The bins stayed out all week." in text
    url = reverse("violation_letter", args=[v.pk])
    client.force_login(w["own"])
    for part in ("hearing", "decision"):
        assert client.get(f"{url}?letter={part}").status_code == 200
    assert client.get(f"{url}?letter=other").status_code == 404


def test_the_letters_go_by_email_or_mail_from_the_page(w, client):
    v = _hearing(w)
    client.force_login(w["board"])
    page = client.get(reverse("violation_detail", args=[v.pk])).content.decode()
    assert reverse("document_send", args=["violation_notice", f"{v.pk}-hearing"]) in page
    mail.outbox.clear()
    result = document_send.send(
        "violation_notice", f"{v.pk}-hearing", channel="email", actor=w["board"]
    )
    assert result["emailed"] == 2
    assert mail.outbox[0].attachments[0][0] == "violation-hearing.pdf"
    for key in (f"{v.pk}-decision", f"{v.pk}-other", "0-hearing"):
        with pytest.raises(Http404):
            document_send.load("violation_notice", key, w["board"])


def test_another_owner_reaches_neither_letter(w, client):
    v = _hearing(w)
    client.force_login(make_member(lots=[LotFactory()]))
    url = reverse("violation_letter", args=[v.pk])
    for part in ("notice", "hearing"):
        assert client.get(f"{url}?letter={part}").status_code == 404


def test_a_former_owner_never_opens_the_buyers_letter(w, client, time_machine):
    v = W.apply(w["v"], "send_notice", actor=w["board"])
    time_machine.move_to(timezone.now() + datetime.timedelta(days=3))
    buyer = make_member(email="buyer@example.com")
    community.transfer_lot(lot=w["lot"], new_owners=[buyer.person], actor=SYSTEM)
    time_machine.move_to(timezone.now() + datetime.timedelta(days=1))
    v = _notice_to_the_buyer(v, w)
    services.schedule_hearing(
        v,
        at=timezone.now() + datetime.timedelta(days=20),
        place="Clubhouse",
        actor=w["board"],
    )
    v.refresh_from_db()
    url = reverse("violation_letter", args=[v.pk])
    client.force_login(w["own"])
    assert client.get(url).status_code == 200  # their own notice
    assert client.get(f"{url}?letter=hearing").status_code == 404
    client.force_login(buyer)
    assert client.get(f"{url}?letter=hearing").status_code == 200


def test_a_board_member_never_sets_the_hearing_at_their_own_home(w, client):
    lot = LotFactory()
    member = make_member(board=True, lots=[lot])
    v = services.report(lot=lot, category="trash", description="x", actor=w["board"])
    v = W.apply(v, "send_notice", actor=w["board"])
    with pytest.raises(WorkflowError):
        services.schedule_hearing(
            v,
            at=timezone.now() + datetime.timedelta(days=20),
            place="Clubhouse",
            actor=member,
        )
    client.force_login(member)
    page = client.get(reverse("violation_detail", args=[v.pk])).content.decode()
    assert 'data-testid="hearing-form"' not in page


def test_a_report_withdrawn_before_its_notice_tells_nobody(w, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        mail.outbox.clear()
        W.apply(w["v"], "dismiss", actor=w["board"], note="Not a violation")
    assert not mail.outbox
    assert services.letters_for(w["v"], w["board"]) == []


def test_a_notice_sent_before_the_words_were_kept(w):
    v = W.apply(w["v"], "send_notice", actor=w["board"])
    Violation.objects.unscoped("t").filter(pk=v.pk).update(notice_words_kept=False)
    v.refresh_from_db()
    text = " ".join(pdf_text(services.notice_letter(v)).split())
    assert "14 days, Rules §2" in text
    community.set_rule(key="violation.cure_days", value="30", citation="Rules §9", actor=SYSTEM)
    text = " ".join(pdf_text(services.notice_letter(v)).split())
    assert "Rules §9" not in text and "30 days" not in text


def test_a_buyer_told_of_the_hearing_is_told_the_decision(
    w, client, time_machine, django_capture_on_commit_callbacks
):
    v = _hearing(w)
    time_machine.move_to(timezone.now() + datetime.timedelta(days=3))
    buyer = make_member(email="buyer@example.com")
    community.transfer_lot(lot=w["lot"], new_owners=[buyer.person], actor=SYSTEM)
    v = _notice_to_the_buyer(v, w)
    services.schedule_hearing(
        v, at=timezone.now() + datetime.timedelta(days=20), place="Clubhouse", actor=w["board"]
    )
    v.refresh_from_db()
    time_machine.move_to(timezone.now() + datetime.timedelta(days=2))
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        v = W.apply(v, "uphold", actor=w["board"], note="Upheld")
    assert any("buyer@example.com" in m.to for m in mail.outbox)
    url = reverse("violation_detail", args=[v.pk])
    client.force_login(buyer)
    assert client.get(url).status_code == 200
    # Whoever buys the home after the decision doesn't see it.
    time_machine.move_to(timezone.now() + datetime.timedelta(days=5))
    later = make_member(email="later@example.com")
    community.transfer_lot(lot=w["lot"], new_owners=[later.person], actor=SYSTEM)
    client.force_login(later)
    assert client.get(url).status_code == 404


def test_the_board_sees_by_when_to_mail_the_hearing_letter(w, client):
    v = _hearing(w, days=20)
    client.force_login(w["board"])
    page = client.get(reverse("violation_detail", args=[v.pk])).content.decode()
    by = services.hearing_letter_by(v)
    assert f"mail the hearing notice by {by:%B} {by.day}, {by.year}" in page


def test_a_buyer_never_gets_what_was_upheld_for_the_seller(
    w, client, time_machine, django_capture_on_commit_callbacks
):
    """An upheld matter marked cured, or closed, after the sale stays the seller's."""
    v = W.apply(_hearing(w), "uphold", actor=w["board"], note="Upheld")
    decided = services.letter_moment(v, "decision")
    time_machine.move_to(timezone.now() + datetime.timedelta(days=5))
    buyer = make_member(email="buyer@example.com")
    community.transfer_lot(lot=w["lot"], new_owners=[buyer.person], actor=SYSTEM)
    time_machine.move_to(timezone.now() + datetime.timedelta(days=5))
    v.refresh_from_db()
    client.force_login(buyer)
    mail.outbox.clear()
    for step in ("mark_cured", "close"):
        with django_capture_on_commit_callbacks(execute=True):
            v = W.apply(v, step, actor=w["board"])
        assert client.get(reverse("violation_detail", args=[v.pk])).status_code == 404
        # The decision letter stays the seller's: what was upheld, on that day.
        assert services.letter_moment(v, "decision") == decided
        assert client.get(reverse("violation_letter", args=[v.pk])).status_code == 404
    assert not any("buyer@example.com" in m.to for m in mail.outbox)
    client.force_login(w["own"])
    assert client.get(reverse("violation_detail", args=[v.pk])).status_code == 200


def test_a_decision_the_morning_of_the_sale_is_still_the_sellers(w, client, time_machine):
    """Decided in the morning, sold in the afternoon: the letter and the page stay."""
    v = _hearing(w)
    time_machine.move_to(timezone.now() + datetime.timedelta(days=5))
    added = make_member(lots=[w["lot"]], since=timezone.localdate())
    day = timezone.localtime(timezone.now() + datetime.timedelta(days=5))
    time_machine.move_to(day.replace(hour=9, minute=0))
    v = W.apply(v, "uphold", actor=w["board"], note="Upheld")
    decided = services.letter_moment(v, "decision")
    time_machine.move_to(day.replace(hour=15, minute=0))
    buyer = make_member()
    community.transfer_lot(lot=w["lot"], new_owners=[buyer.person], actor=SYSTEM)
    v.refresh_from_db()
    assert decided and services.letter_moment(v, "decision") == decided
    url = reverse("violation_detail", args=[v.pk])
    for reader, code in ((w["own"], 200), (added, 200), (buyer, 404)):
        client.force_login(reader)
        assert client.get(url).status_code == code


def test_a_sale_recorded_late_keeps_the_decision_with_the_seller(w, client, time_machine):
    v = _hearing(w)
    time_machine.move_to(timezone.now() + datetime.timedelta(days=10))
    v = W.apply(v, "uphold", actor=w["board"], note="Upheld")
    time_machine.move_to(timezone.now() + datetime.timedelta(days=2))
    buyer = make_member()
    community.transfer_lot(
        lot=w["lot"], new_owners=[buyer.person], transfer_date=days_ago(6), actor=SYSTEM
    )
    client.force_login(buyer)
    assert client.get(reverse("violation_detail", args=[v.pk])).status_code == 404


def test_the_sellers_hearing_letter_never_reaches_the_buyer(w, client, time_machine):
    v = _hearing(w, note="Bring the photos")
    time_machine.move_to(timezone.now() + datetime.timedelta(days=3))
    buyer = make_member()
    community.transfer_lot(lot=w["lot"], new_owners=[buyer.person], actor=SYSTEM)
    v = _notice_to_the_buyer(v, w)
    letter = reverse("violation_letter", args=[v.pk]) + "?letter=hearing"
    for user in (buyer, w["board"]):  # nor does the board send it again
        assert services.letters_for(v, user) == ["notice"]
        client.force_login(user)
        assert client.get(letter).status_code == 404


def test_a_notice_withdrawn_after_the_sale_has_no_decision_letter(w, time_machine):
    """The board withdraws the seller's notice: nothing to tell the buyer."""
    v = W.apply(w["v"], "send_notice", actor=w["board"])
    time_machine.move_to(timezone.now() + datetime.timedelta(days=3))
    community.transfer_lot(lot=w["lot"], new_owners=[make_member().person], actor=SYSTEM)
    v.refresh_from_db()
    v = W.apply(v, "dismiss", actor=w["board"], note="Moot")
    assert services.letters_for(v, w["board"]) == ["notice"]


def test_a_co_owner_added_later_keeps_the_decision_once_closed(w, client, time_machine):
    v = _hearing(w)
    time_machine.move_to(timezone.now() + datetime.timedelta(days=2))
    added = make_member(lots=[w["lot"]], since=timezone.localdate())
    time_machine.move_to(timezone.now() + datetime.timedelta(days=2))
    v = W.apply(v, "uphold", actor=w["board"], note="Upheld")
    client.force_login(added)
    url = reverse("violation_detail", args=[v.pk])
    assert client.get(url).status_code == 200
    W.apply(v, "close", actor=w["board"])
    assert client.get(url).status_code == 200
    # As history too, once they have sold.
    time_machine.move_to(timezone.now() + datetime.timedelta(days=9))
    community.transfer_lot(lot=w["lot"], new_owners=[make_member().person], actor=SYSTEM)
    client.force_login(added)
    assert client.get(url).status_code == 200


def test_a_former_owner_has_no_to_do_for_the_home_they_sold(w, time_machine):
    with system_access("t"):
        seller = Person.objects.get(user=w["own"])
    make_home = LotFactory()
    community.record_ownership(person=seller, lot=make_home, start_date=days_ago(9), actor=SYSTEM)
    v = W.apply(w["v"], "send_notice", actor=w["board"])
    assert _items(w["own"])
    time_machine.move_to(timezone.now() + datetime.timedelta(days=3))
    buyer = make_member()
    community.transfer_lot(lot=w["lot"], new_owners=[buyer.person], actor=SYSTEM)
    v = _notice_to_the_buyer(v, w)
    services.schedule_hearing(
        v, at=timezone.now() + datetime.timedelta(days=20), place="Clubhouse", actor=w["board"]
    )
    assert not _items(w["own"]) and _items(buyer)


def test_without_the_script_the_server_asks_before_a_decision_goes_out(w, client):
    """D-ASK: a step that emails the owners asks for SEND; a step that doesn't, never."""
    v = W.apply(w["v"], "send_notice", actor=w["board"])
    services.respond(v, text="Not mine", actor=w["own"])
    client.force_login(w["board"])
    page = client.get(reverse("violation_detail", args=[v.pk])).content.decode()
    form = page[page.index('data-testid="next-steps"') :]
    signed = re.findall(r'name="send_check" value="([^"]+)"', form[: form.index("</form>")])
    assert signed and 'name="wf_step" value="uphold"' in form
    url = reverse("violation_action", args=[v.pk, "uphold"])
    data = {"note": "Bins stay in", "send_check": signed, "wf_step": "uphold"}
    asked = client.post(url, data).content.decode()
    v.refresh_from_db()
    assert 'data-testid="send-confirm-page"' in asked and v.state == "responded"
    client.post(url, data | {"send_asked": "1", "send_word": "SEND"})
    v.refresh_from_db()
    assert v.state != "responded"


def test_a_sale_recorded_after_the_notice_and_the_decision_shows_the_buyer_neither(
    w, client, time_machine
):
    """The deed is from before the notice, and nobody had told the board (#765)."""
    time_machine.move_to(timezone.now() + datetime.timedelta(days=10))
    v = _hearing(w)
    time_machine.move_to(timezone.now() + datetime.timedelta(days=5))
    v = W.apply(v, "uphold", actor=w["board"], note="Upheld")
    time_machine.move_to(timezone.now() + datetime.timedelta(days=2))
    buyer = make_member()
    community.transfer_lot(
        lot=w["lot"], new_owners=[buyer.person], transfer_date=days_ago(9), actor=SYSTEM
    )
    client.force_login(buyer)
    assert client.get(reverse("violation_detail", args=[v.pk])).status_code == 404
    with system_access("t"):
        account = Account.objects.get(lot=w["lot"], closed_on__isnull=True)
        summary = yearly_summary.current_era(w["lot"], account, timezone.localdate().year)
    assert summary.violations == []  # nor in the summary that is sent to them
    client.force_login(w["board"])
    assert client.get(reverse("violation_detail", args=[v.pk])).status_code == 200


def test_a_co_owner_recorded_late_still_reads_what_was_decided(w, client, time_machine):
    """One of the owners the notice went to stays: it is the new co-owner's home's too."""
    time_machine.move_to(timezone.now() + datetime.timedelta(days=10))
    v = _hearing(w)
    time_machine.move_to(timezone.now() + datetime.timedelta(days=5))
    v = W.apply(v, "uphold", actor=w["board"], note="Upheld")
    time_machine.move_to(timezone.now() + datetime.timedelta(days=2))
    new = make_member()
    community.transfer_lot(
        lot=w["lot"],
        new_owners=[w["own"].person, new.person],
        transfer_date=days_ago(9),
        actor=SYSTEM,
    )
    for user in (new, w["own"]):
        client.force_login(user)
        assert client.get(reverse("violation_detail", args=[v.pk])).status_code == 200
    # The one who was on record then sells their share a while later.
    time_machine.move_to(timezone.now() + datetime.timedelta(days=60))
    community.transfer_lot(lot=w["lot"], new_owners=[new.person], actor=SYSTEM)
    client.force_login(new)
    assert client.get(reverse("violation_detail", args=[v.pk])).status_code == 200
