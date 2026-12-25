"""A neighbor's objection stands out on an ARC request (owner 2026-12-24): a
red label with an icon, the comment in normal text, objections first and
counted on their own, and a notice at the top for reviewers who are not
recused, also for an objection written on a signed paper form. Who sees what
stays as it was, and an objection still decides nothing."""

import re

import pytest
from django.core import mail
from django.urls import reverse

from arc import services, signoffs
from arc.models import (
    ArcState,
    ScanReading,
    SignoffProposal,
    SignoffRequest,
    SignoffState,
)
from arc.tests import test_signoffs
from arc.tests.test_paper_acknowledged import _paper, _sent
from community.models import Role
from community.tests.factories import make_member
from core.my_items import items_for
from core.scoping import system_access

pytestmark = pytest.mark.django_db

w = test_signoffs.w  # the shared fixture

LONG = "The shed would block the light to our kitchen. " * 4 + "Please move it."


def _object(w, rows, comment=LONG):
    return signoffs.respond(
        rows[w["portal_lot"].pk],
        position=SignoffState.OBJECTED,
        signer_name="Nina Neighbor",
        comment=comment,
        channel="portal",
        actor=w["neighbor"],
    )


def _mark_on_paper(w, signoff):
    """A scanned form with an objection on it, confirmed by a person."""
    with system_access("t"):
        reading = ScanReading.objects.create(
            arc_request=w["req"], attachment_id=1, requested_by=w["board"], state="done"
        )
        proposal = SignoffProposal.objects.create(
            reading=reading,
            signoff=signoff,
            signer_name="Pat Paper",
            position=signoffs.PROPOSAL_OBJECTION_MARKED,
            confidence=90,
        )
    signoffs.confirm_proposal(proposal, actor=make_member(roles=[Role.MANAGER]))


def _in_review(w):
    with system_access("t"):
        type(w["req"]).objects.filter(pk=w["req"].pk).update(state=ArcState.IN_REVIEW)
    w["req"].refresh_from_db()


def _page(client, who, w):
    client.force_login(who)
    return client.get(reverse("arc_detail", args=[w["req"].pk])).content.decode()


def _cards(page):
    return page.split('data-testid="signoff-row"')[1:]


def test_an_objection_is_labeled_first_and_its_comment_reads_in_full(
    client, w, django_capture_on_commit_callbacks
):
    rows = _sent(w, django_capture_on_commit_callbacks)
    _paper(rows[w["paper_lot"].pk], make_member(roles=[Role.MANAGER]))
    _object(w, rows)
    page = _page(client, w["board"], w)
    first, second = _cards(page)
    label = first.split('data-testid="objects"')[1].split("</span>")[0]
    assert "<svg" in label and "Objects" in label  # never color alone
    assert "tone-danger" in first and 'data-testid="objects"' not in second
    comment = re.search(r'<p data-testid="signoff-comment">(.*?)</p>', first, re.S).group(1)
    assert LONG in comment
    count = page.split('data-testid="objection-count"')[1].split("</span>")[0]
    assert "<svg" in count and "1 objection" in count
    assert "1 acknowledged on paper" in page
    assert "they do not decide the request" in page


def test_reviewers_are_pointed_to_it_while_it_can_inform_the_decision(
    client, w, django_capture_on_commit_callbacks
):
    rows = _sent(w, django_capture_on_commit_callbacks)
    assert "objection-notice" not in _page(client, w["board"], w)  # nobody objects
    _object(w, rows)
    _in_review(w)
    page = _page(client, w["board"], w)
    notice = page.split('data-testid="objection-notice"')[1].split("</div>")[0]
    target = f"neighbor-{rows[w['portal_lot'].pk].pk}"
    assert "1 neighbor objection" in notice and f'href="#{target}"' in notice
    assert f'id="{target}"' in page and "do not decide" in notice
    assert page.index('data-testid="item-top"') < page.index("objection-notice")
    assert page.index("objection-notice") < page.index('data-testid="item-main"')
    with system_access("t"):
        type(w["req"]).objects.filter(pk=w["req"].pk).update(state=ArcState.APPROVED)
    assert "objection-notice" not in _page(client, w["board"], w)


def test_the_applicant_sees_what_they_saw_before_and_no_reviewer_notice(
    client, w, django_capture_on_commit_callbacks
):
    rows = _sent(w, django_capture_on_commit_callbacks)
    _object(w, rows)
    page = _page(client, w["applicant"], w)
    assert 'data-testid="objects"' in page and "The shed would block" in page
    assert "Please move it." not in page  # the start of a long comment only, as before
    assert "objection-notice" not in page and "vote-objections" not in page


def test_a_recused_board_member_gets_no_notice_and_no_mark_in_the_queue(
    client, w, django_capture_on_commit_callbacks
):
    rows = _sent(w, django_capture_on_commit_callbacks)
    _object(w, rows)
    recused = make_member(board=True, lots=[w["portal_lot"]])
    assert services.is_recused(recused, w["req"])
    page = _page(client, recused, w)
    assert "objection-notice" not in page and "Please move it." not in page
    queue = reverse("arc_list") + "?show=open"
    assert "arc-objections-badge" not in client.get(queue).content.decode()
    client.force_login(w["board"])
    badge = client.get(queue).content.decode().split('data-testid="arc-objections-badge"')[1]
    assert "1 neighbor objection" in badge.split("</span>")[0]


def test_an_owner_of_another_home_still_cannot_open_it(
    client, w, django_capture_on_commit_callbacks
):
    rows = _sent(w, django_capture_on_commit_callbacks)
    _object(w, rows)
    client.force_login(w["neighbor"])
    assert client.get(reverse("arc_detail", args=[w["req"].pk])).status_code == 404


def test_an_objection_on_a_paper_form_counts_until_they_answer_online(
    client, w, django_capture_on_commit_callbacks
):
    rows = _sent(w, django_capture_on_commit_callbacks)
    signoff = rows[w["portal_lot"].pk]
    _paper(signoff, make_member(roles=[Role.MANAGER]))
    assert signoffs.open_objections([w["req"].pk]) == {}
    _mark_on_paper(w, signoff)
    assert signoffs.open_objections([w["req"].pk]) == {w["req"].pk: 1}
    page = _page(client, w["board"], w)
    assert "Objection on the paper form" in _cards(page)[0]
    assert "1 objection" in page and "on a signed paper form" in page
    assert "1 acknowledged on paper" not in page  # the same neighbor is counted once
    signoff.refresh_from_db()
    assert signoff.state == SignoffState.ACKNOWLEDGED  # recorded as before
    signoffs.respond(
        signoff, position="approved", signer_name="Nina", channel="portal", actor=w["neighbor"]
    )
    assert signoffs.open_objections([w["req"].pk]) == {}
    assert "objection-notice" not in _page(client, w["board"], w)


def test_a_paper_form_signed_later_does_not_hide_the_objection(
    client, w, django_capture_on_commit_callbacks
):
    rows = _sent(w, django_capture_on_commit_callbacks)
    _object(w, rows, comment="Too close to our fence.")
    _paper(rows[w["portal_lot"].pk], make_member(roles=[Role.MANAGER]), name="Co Owner")
    first = _cards(_page(client, w["board"], w))[0]
    assert 'data-testid="objects"' in first and "Too close to our fence." in first
    signed = first.split('data-testid="signed-as"')[1].split("</span>")[0]
    assert "Nina Neighbor" in signed
    assert "Co Owner" in first.split('data-testid="earlier-answers"')[1]


def test_an_objection_before_the_changes_is_no_longer_counted(
    w, django_capture_on_commit_callbacks
):
    rows = _sent(w, django_capture_on_commit_callbacks)
    _object(w, rows)
    with system_access("t"):
        services._ask_neighbors_again(w["req"])
    assert signoffs.open_objections([w["req"].pk]) == {}
    assert signoffs.summary(w["req"])["objections"] == []


def test_a_reviewers_to_do_names_the_objection(w, django_capture_on_commit_callbacks):
    rows = _sent(w, django_capture_on_commit_callbacks)
    _object(w, rows)
    _in_review(w)
    reviewer = make_member(roles=[Role.ARC_REVIEWER])
    details = [i.detail for i in items_for(reviewer) if f"#{w['req'].pk} " in i.title]
    assert any("Your vote is needed" in d and "1 neighbor objection" in d for d in details)


def test_the_emails_say_so_without_the_name_or_the_comment(w, django_capture_on_commit_callbacks):
    rows = _sent(w, django_capture_on_commit_callbacks)
    _paper(rows[w["paper_lot"].pk], make_member(roles=[Role.MANAGER]))
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        _object(w, rows)
    sent = [m for m in mail.outbox if "acknowledgments are in" in m.subject]
    assert len(sent) == 1
    assert "1 neighbor objects" in sent[0].body and "Good news" not in sent[0].body
    assert "Nina" not in sent[0].body and "kitchen" not in sent[0].body


def test_a_late_objection_is_named_in_the_committees_email(
    w, monkeypatch, django_capture_on_commit_callbacks
):
    rows = _sent(w, django_capture_on_commit_callbacks)
    with system_access("t"):
        SignoffRequest.objects.filter(pk=rows[w["portal_lot"].pk].pk).update(
            state=SignoffState.NO_RESPONSE
        )
    _in_review(w)
    told = []
    monkeypatch.setattr(
        "comms.threads.notify_staff", lambda kind, obj, *, event: told.append(event)
    )
    rows[w["portal_lot"].pk].refresh_from_db()
    _object(w, rows)
    assert told == ["late_objection"]


def test_the_board_packet_puts_objections_first(w, django_capture_on_commit_callbacks):
    from types import SimpleNamespace

    from governance import packet_sections

    rows = _sent(w, django_capture_on_commit_callbacks)
    _object(w, rows)
    out = packet_sections._arc(SimpleNamespace(source_id=w["req"].pk), SimpleNamespace(owner=False))
    text = [line[1] for line in out[1]]
    heading = text.index("**Neighbor sign-offs**")
    assert text[heading + 1] == "**Neighbors who object: 1**"
    # A paper form with an objection counts there, and only there.
    _mark_on_paper(w, rows[w["paper_lot"].pk])
    out = packet_sections._arc(SimpleNamespace(source_id=w["req"].pk), SimpleNamespace(owner=False))
    text = [line[1] for line in out[1]]
    heading = text.index("**Neighbor sign-offs**")
    assert text[heading + 1 : heading + 3] == ["**Neighbors who object: 2**", ""]


def test_the_last_answer_on_paper_with_an_objection_is_no_good_news(
    w, django_capture_on_commit_callbacks
):
    rows = _sent(w, django_capture_on_commit_callbacks)
    _paper(rows[w["portal_lot"].pk], make_member(roles=[Role.MANAGER]))
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        _mark_on_paper(w, rows[w["paper_lot"].pk])
    w["req"].refresh_from_db()
    assert w["req"].state == ArcState.SUBMITTED
    (sent,) = [m for m in mail.outbox if "acknowledgments are in" in m.subject]
    assert "1 neighbor objects" in sent.body and "Good news" not in sent.body


def test_a_late_paper_objection_is_named_to_the_committee(
    w, monkeypatch, django_capture_on_commit_callbacks
):
    rows = _sent(w, django_capture_on_commit_callbacks)
    signoff = rows[w["paper_lot"].pk]
    with system_access("t"):
        SignoffRequest.objects.filter(pk=signoff.pk).update(state=SignoffState.NO_RESPONSE)
    _in_review(w)
    told = []
    monkeypatch.setattr(
        "comms.threads.notify_staff", lambda kind, obj, *, event: told.append(event)
    )
    _mark_on_paper(w, signoff)
    assert told == ["late_objection"]


def test_a_clean_form_for_the_changed_project_ends_a_paper_objection(
    w, django_capture_on_commit_callbacks
):
    rows = _sent(w, django_capture_on_commit_callbacks)
    signoff = rows[w["paper_lot"].pk]
    _mark_on_paper(w, signoff)
    assert signoffs.open_objections([w["req"].pk]) == {w["req"].pk: 1}
    with system_access("t"):
        services._ask_neighbors_again(w["req"])
    with django_capture_on_commit_callbacks(execute=True):
        signoffs.send_signoffs(w["req"], actor=w["applicant"])
    signoff.refresh_from_db()
    _paper(signoff, make_member(roles=[Role.MANAGER]))
    assert signoffs.open_objections([w["req"].pk]) == {}
    assert signoffs.summary(w["req"])["objections"] == []
    # The same when the clean form arrives before the project is sent out again.
    _mark_on_paper(w, signoff)
    assert signoffs.open_objections([w["req"].pk]) == {w["req"].pk: 1}
    with system_access("t"):
        services._ask_neighbors_again(w["req"])
    signoff.refresh_from_db()
    _paper(signoff, make_member(roles=[Role.MANAGER]))
    assert signoffs.open_objections([w["req"].pk]) == {}


def test_a_co_owners_objection_on_paper_after_an_online_answer_counts(
    client, w, django_capture_on_commit_callbacks
):
    rows = _sent(w, django_capture_on_commit_callbacks)
    signoff = rows[w["portal_lot"].pk]
    signoffs.respond(
        signoff, position="approved", signer_name="Nina", channel="portal", actor=w["neighbor"]
    )
    _mark_on_paper(w, signoff)
    signoff.refresh_from_db()
    assert signoff.state == SignoffState.APPROVED  # what is recorded stays
    assert signoffs.open_objections([w["req"].pk]) == {w["req"].pk: 1}
    page = _page(client, w["board"], w)
    assert "Objection on the paper form" in page and "1 no objection" not in page


def test_a_clean_co_owner_form_keeps_the_objecting_signer_and_every_comment(
    client, w, django_capture_on_commit_callbacks
):
    rows = _sent(w, django_capture_on_commit_callbacks)
    signoff = rows[w["paper_lot"].pk]
    _mark_on_paper(w, signoff)
    signoffs.respond(
        signoff,
        position=SignoffState.ACKNOWLEDGED,
        signer_name="Co Owner",
        comment="Mind the drainage swale.",
        channel="paper",
        actor=make_member(roles=[Role.MANAGER]),
    )
    card = _cards(_page(client, w["board"], w))[0]
    assert "Objection on the paper form" in card
    assert "Pat Paper" in card.split('data-testid="signed-as"')[1].split("</span>")[0]
    assert "Mind the drainage swale." in card.split('data-testid="earlier-answers"')[1]


def test_an_emailed_paper_forms_objection_is_counted_from_its_own_answer(
    w, monkeypatch, django_capture_on_commit_callbacks
):
    rows = _sent(w, django_capture_on_commit_callbacks)
    signoff = rows[w["paper_lot"].pk]
    answer = _paper(signoff, make_member(roles=[Role.MANAGER]))
    monkeypatch.setattr("arc.paper.objection_marked_ids", lambda *r: {signoff.pk: {answer.pk}})
    assert signoffs.open_objections([w["req"].pk]) == {w["req"].pk: 1}


def test_only_someone_who_votes_is_told_before_you_decide(
    client, w, django_capture_on_commit_callbacks
):
    rows = _sent(w, django_capture_on_commit_callbacks)
    _object(w, rows)
    _in_review(w)

    def notice(who):
        return _page(client, who, w).split('data-testid="objection-notice"')[1].split("</div>")[0]

    assert "before you decide" in notice(make_member(roles=[Role.ARC_REVIEWER]))
    assert "before the request is decided" in notice(make_member(roles=[Role.MANAGER]))


def test_two_owners_on_one_scan_and_only_the_one_who_marked_it_objects(
    client, w, django_capture_on_commit_callbacks
):
    rows = _sent(w, django_capture_on_commit_callbacks)
    signoff = rows[w["paper_lot"].pk]
    _mark_on_paper(w, signoff)
    with system_access("t"):
        clean = SignoffProposal.objects.create(
            reading=ScanReading.objects.get(arc_request=w["req"]),
            signoff=signoff,
            signer_name="Casey Paper",
            position=SignoffState.ACKNOWLEDGED,
        )
    signoffs.confirm_proposal(clean, actor=make_member(roles=[Role.MANAGER]))
    card = _cards(_page(client, w["board"], w))[0]
    assert "Pat Paper" in card.split('data-testid="signed-as"')[1].split("</span>")[0]
    assert "Casey Paper" in card.split('data-testid="earlier-answers"')[1]


def test_an_objection_after_a_paper_form_is_named_to_the_committee(
    w, monkeypatch, django_capture_on_commit_callbacks
):
    # Not late (they had signed on paper), but the request is already in review.
    rows = _sent(w, django_capture_on_commit_callbacks)
    _paper(rows[w["portal_lot"].pk], make_member(roles=[Role.MANAGER]))
    _in_review(w)
    told = []
    monkeypatch.setattr(
        "comms.threads.notify_staff", lambda kind, obj, *, event: told.append(event)
    )
    _object(w, signoffs_by_lot(w))
    assert told == ["new_objection"]
    from comms.threads import STAFF_EVENTS

    assert "objected on" in STAFF_EVENTS["new_objection"][1]


def signoffs_by_lot(w):
    with system_access("t"):
        return {s.lot_id: s for s in SignoffRequest.objects.filter(arc_request=w["req"])}


def test_the_objection_stays_marked_while_a_permit_is_checked(
    client, w, django_capture_on_commit_callbacks
):
    rows = _sent(w, django_capture_on_commit_callbacks)
    _object(w, rows)
    with system_access("t"):
        type(w["req"]).objects.filter(pk=w["req"].pk).update(state=ArcState.PERMIT_REVIEW)
    assert "objection-notice" in _page(client, w["board"], w)
    reviewer = make_member(roles=[Role.ARC_REVIEWER])
    (item,) = [i for i in items_for(reviewer) if "township permit" in i.detail]
    assert "1 neighbor objection" in item.detail


def test_one_scanned_signature_is_recorded_once(w, django_capture_on_commit_callbacks):
    rows = _sent(w, django_capture_on_commit_callbacks)
    signoff = rows[w["paper_lot"].pk]
    _mark_on_paper(w, signoff)
    with system_access("t"):
        stale = SignoffProposal.objects.select_related("reading", "signoff").get(signoff=signoff)
        answers = signoff.responses.count()
    stale.state = "pending"  # read before the first click was saved
    with pytest.raises(signoffs.SignoffError, match="already been dealt with"):
        signoffs.confirm_proposal(
            stale, actor=make_member(roles=[Role.MANAGER]), retarget=rows[w["portal_lot"].pk]
        )
    with system_access("t"):
        assert signoff.responses.count() == answers
        # The refused click moved nothing: the mark stays with the home that signed.
        assert SignoffProposal.objects.get(pk=stale.pk).signoff_id == signoff.pk


def test_the_applicant_never_reads_a_comment_an_answer_replaced(
    client, w, django_capture_on_commit_callbacks
):
    rows = _sent(w, django_capture_on_commit_callbacks)
    _object(w, rows, comment="Your fence is ugly.")
    with system_access("t"):
        SignoffRequest.objects.filter(pk=rows[w["portal_lot"].pk].pk).update(
            state=SignoffState.PENDING
        )
    signoffs.respond(
        signoffs_by_lot(w)[w["portal_lot"].pk],
        position="approved",
        signer_name="Nina",
        channel="portal",
        actor=w["neighbor"],
    )
    assert "Your fence is ugly." in _page(client, w["board"], w)
    page = _page(client, w["applicant"], w)
    assert 'data-testid="earlier-answers"' in page and "ugly" not in page
