"""Owner feedback from testing the dev site, 2026-12-08 late evening (0.88.0).

1. "Start a home change request (ARC)".
2. A refused upload's error shows beside the upload that failed.
3. The applicant removes a wrongly uploaded plan or photo, only in draft.
4. The neighbor acknowledgments card's actions are one row; chips never wrap.
5. One warm, clear neighbor email for every neighbor.
6. BUG: "Send by email" left the neighbor "not asked yet".
7. Who can vote, who has voted, Remind; My items for every eligible voter.
8. BUG: a committee member's vote needs no citation and no minutes reference,
   and a refused vote leaves nothing behind.
9. The decision panel's long text is one line plus "How this works".
"""

import re
from pathlib import Path

import pytest
from django.core import mail
from django.urls import reverse

from arc import services, signoffs
from arc.models import (
    ArcFileRemoval,
    ArcRequest,
    ArcState,
    DecisionVote,
    SignoffRequest,
    SignoffState,
    VoteReminder,
)
from arc.tests.test_signoffs import w as nw  # noqa: F401
from arc.tests.test_two_votes_send_back import in_review, w  # noqa: F401
from audit.models import AuditEvent
from community import services as community
from community.models import Role
from community.tests.factories import make_member
from core.append_only import AppendOnlyError
from core.my_items import items_for
from core.scoping import system_access
from documents.attachments import attach, attachments_for
from documents.tests.helpers import pdf

pytestmark = pytest.mark.django_db

REVIEW = services.VoteStage.REVIEW


def _page(client, who, req, anchor=""):
    client.force_login(who)
    return client.get(reverse("arc_detail", args=[req.pk])).content.decode()


def _panel(page):
    """The decision panel and, for a member who can vote, the vote form under the description
    (owner 2026-12-11: the form moved to the wide column; the panel keeps the summary)."""
    panel = page.split('data-testid="arc-decision-panel"')[1].split("</section>")[0]
    if 'data-testid="arc-vote-form"' in page:
        panel += page.split('data-testid="arc-vote-form"')[1].split("</section>")[0]
    return panel


def _short_committee(w, near=True):  # noqa: F811
    """Two committee members must agree, but only r1 may: r2 and r3 leave.
    ``near``: the review deadline is close, so the referral is due."""
    from arc.tests.test_two_votes_send_back import near_deadline
    from community.models import RoleAssignment

    with system_access("t"):
        for who in (w["r2"], w["r3"]):
            RoleAssignment.objects.filter(person__user=who).delete()
    req = in_review(w)
    return near_deadline(req) if near else req


def _vote_items(user, req):
    return [i for i in items_for(user) if f"#{req.pk} " in i.title and "vote" in (i.detail or "")]


# --- 1. The (ARC) label ----------------------------------------------------------------------


def test_requests_page_and_arc_list_say_arc(client, w):  # noqa: F811
    for path in ("templates/operations/requests.html", "templates/arc/list.html"):
        text = Path(path).read_text()
        assert "Start a home change request (ARC)" in text
        assert re.search(r"Start a home change request(?! \(ARC\))", text) is None


# --- 8. A committee member's vote (the serious bug) ------------------------------------------


def test_a_lone_committee_member_votes_without_citation_or_minutes(w):  # noqa: F811
    req = _short_committee(w)
    pending = services.decide(req, outcome=ArcState.APPROVED, actor=w["r1"])
    assert not pending
    req.refresh_from_db()
    # Too few may decide: referred to the board meeting, and the vote counts.
    assert req.referred_stage == REVIEW
    vote = DecisionVote.objects.get(request=req)
    assert vote.voter_id == w["r1"].pk and vote.at_board_meeting == ""
    assert w["r1"].pk in services.eligible_ids(req, REVIEW)
    assert not services.needs_meeting_reference(req, REVIEW, w["r1"])
    # The committee member can change their vote, still without a reference.
    services.decide(req, outcome=ArcState.APPROVED, citation="Decl §9.3", actor=w["r1"])
    assert DecisionVote.objects.filter(request=req, voter=w["r1"]).count() == 2
    # A board member votes at the meeting, with the minutes: that decides.
    decision = services.decide(
        req, outcome=ArcState.APPROVED, at_meeting="Minutes 2026-12-10 item 4", actor=w["b1"]
    )
    assert decision and decision.at_board_meeting == "Minutes 2026-12-10 item 4"
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED
    assert sorted(decision.agreed_by) == sorted([w["r1"].pk, w["b1"].pk])


def test_a_refused_vote_leaves_nothing_behind(w):  # noqa: F811
    from governance.models_agenda import AgendaItem

    req = _short_committee(w)
    assert not req.referred_stage
    # A board member's vote would refer it, but has no minutes reference.
    with pytest.raises(services.ArcError, match="minutes"):
        services.decide(req, outcome=ArcState.APPROVED, actor=w["b1"])
    req.refresh_from_db()
    assert not req.referred_stage and req.state == ArcState.IN_REVIEW
    assert not DecisionVote.objects.filter(request=req).exists()
    with system_access("t"):
        assert not AgendaItem.objects.filter(title__contains=f"#{req.pk}").exists()
    assert not AuditEvent.objects.filter(action="arc.referred_to_meeting").exists()
    # A committee member's vote that fails validation leaves nothing either.
    with pytest.raises(services.ArcError):
        services.decide(req, outcome=ArcState.DENIED, reasons="", actor=w["r1"])
    req.refresh_from_db()
    assert not req.referred_stage and not DecisionVote.objects.filter(request=req).exists()


def test_a_board_member_does_not_vote_while_the_committee_can_decide(w):  # noqa: F811
    from django.core.exceptions import PermissionDenied

    req = in_review(w)
    with pytest.raises(PermissionDenied):
        services.decide(req, outcome=ArcState.APPROVED, at_meeting="Minutes", actor=w["b1"])


def test_an_approval_needs_no_citation_a_denial_does(w):  # noqa: F811
    from community.models import GoverningRule

    with system_access("t"):
        GoverningRule.objects.filter(key="arc.review_days").update(citation="")
    req = in_review(w)
    services.decide(req, outcome=ArcState.APPROVED, actor=w["r1"])
    decision = services.decide(req, outcome=ArcState.APPROVED, actor=w["r2"])
    assert decision and decision.citation == ""
    req2 = in_review(w)
    with pytest.raises(services.ArcError, match="governing section"):
        services.decide(req2, outcome=ArcState.DENIED, reasons="Too tall", actor=w["r1"])


def test_the_minutes_field_shows_only_to_a_vote_at_the_board_meeting(client, w):  # noqa: F811
    req = _short_committee(w)
    services.decide(req, outcome=ArcState.APPROVED, actor=w["r1"])
    reviewer = _panel(_page(client, w["r1"], req))
    assert 'name="at_meeting"' not in reviewer
    assert 'name="citation"' in reviewer and "Not needed to approve" in reviewer
    board = _panel(_page(client, w["b1"], req))
    assert 'name="at_meeting"' in board and "required" in board.split('name="at_meeting"')[1][:80]


def test_the_vote_form_posts_for_a_committee_member_on_a_referred_request(client, w):  # noqa: F811
    req = _short_committee(w)
    services.refer_if_short(req, REVIEW)
    client.force_login(w["r1"])
    response = client.post(
        reverse("arc_decide", args=[req.pk, "decision"]), {"outcome": ArcState.APPROVED}
    )
    assert response.status_code == 302 and response["Location"].endswith("#decide")
    assert DecisionVote.objects.filter(request=req, voter=w["r1"]).exists()


def test_an_invalid_vote_goes_back_to_the_vote_form(client, w):  # noqa: F811
    """0.93.0 review BUG-002: the form sits at #vote under the description."""
    req = _short_committee(w)
    services.refer_if_short(req, REVIEW)
    client.force_login(w["r1"])
    response = client.post(
        reverse("arc_decide", args=[req.pk, "decision"]), {"outcome": "nonsense"}
    )
    assert response.status_code == 302 and response["Location"].endswith("#vote")
    assert not DecisionVote.objects.filter(request=req, voter=w["r1"]).exists()


# --- 9. Short text and "How this works" -------------------------------------------------------


def test_the_panel_text_is_one_short_line_and_a_disclosure(client, w):  # noqa: F811
    req = _short_committee(w)
    services.decide(req, outcome=ArcState.APPROVED, actor=w["r1"])
    panel = _panel(_page(client, w["b1"], req))
    line = panel.split('data-testid="decide-rule"')[1].split("</p>")[0]
    assert "board meeting" in line and len(re.sub(r"<[^>]+>", "", line)) < 110
    assert "give the minutes or resolution reference with your vote" not in line
    how = panel.split('data-testid="decide-how"')[1].split("</details>")[0]
    assert "How this works" in how and "Committee members still vote" in how


# --- 7. Who can vote, Remind, My items -------------------------------------------------------


def test_the_panel_lists_who_can_vote_and_who_has(client, w):  # noqa: F811
    req = in_review(w)
    services.decide(req, outcome=ArcState.APPROVED, actor=w["r1"])
    panel = _panel(_page(client, w["b1"], req))
    who = panel.split('data-testid="who-votes"')[1].split("</ul>")[0]
    # r1, r2, r3 may vote; the recused neighbor is listed with why, never reminded.
    assert who.count('data-testid="voter-row"') == 4
    assert who.count('data-testid="voter-voted"') == 1
    assert who.count('data-testid="voter-remind"') == 2
    assert who.count('data-testid="voter-cannot"') == 1
    assert "Recused: a neighboring or affected home" in who
    assert w["neighbor_reviewer"].email not in panel


def test_remind_emails_once_a_day_audited_never_the_recused(
    client,
    w,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    req = in_review(w)
    client.force_login(w["b1"])
    url = reverse("arc_remind", args=[req.pk])
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(url, {"voter": w["r2"].pk})
    assert response.status_code == 302 and response["Location"].endswith("#who-votes")
    assert [m.to for m in mail.outbox] == [[w["r2"].email]]
    assert "Your vote is needed" in mail.outbox[0].subject
    assert reverse("arc_detail", args=[req.pk]) in mail.outbox[0].body
    assert VoteReminder.objects.filter(request=req, voter=w["r2"]).count() == 1
    event = AuditEvent.objects.get(action="arc.vote_reminded")
    assert event.metadata["voter_id"] == w["r2"].pk
    # Rate limited: a second reminder the same day is refused.
    with pytest.raises(services.ArcError, match="last day"):
        services.remind_voter(req, w["r2"].pk, actor=w["b2"])
    # Never a recused person, someone who voted, or oneself.
    with pytest.raises(services.ArcError, match="cannot vote"):
        services.remind_voter(req, w["neighbor_reviewer"].pk, actor=w["b1"])
    services.decide(req, outcome=ArcState.APPROVED, actor=w["r1"])
    with pytest.raises(services.ArcError, match="already voted"):
        services.remind_voter(req, w["r1"].pk, actor=w["b1"])
    with pytest.raises(services.ArcError, match="yourself"):
        services.remind_voter(req, w["r3"].pk, actor=w["r3"])
    assert len(mail.outbox) == 1
    with pytest.raises(AppendOnlyError):
        VoteReminder.objects.get(request=req).delete()


def test_a_recused_person_and_the_owner_cannot_remind(client, w):  # noqa: F811
    from django.core.exceptions import PermissionDenied

    from core.workflow import WorkflowError

    req = in_review(w)
    with pytest.raises((WorkflowError, services.ArcError)):
        services.remind_voter(req, w["r1"].pk, actor=w["neighbor_reviewer"])
    with pytest.raises(PermissionDenied):
        services.remind_voter(req, w["r1"].pk, actor=w["owner"])
    client.force_login(w["owner"])
    client.post(reverse("arc_remind", args=[req.pk]), {"voter": w["r1"].pk})
    assert not VoteReminder.objects.exists()


def test_my_items_ask_every_eligible_voter_once(w):  # noqa: F811
    both = make_member(board=True, roles=[Role.ARC_REVIEWER])
    req = _short_committee(w)
    # Before the referral: the committee members (r1 and both) are asked.
    assert _vote_items(w["r1"], req) and _vote_items(both, req)
    assert not _vote_items(w["b1"], req)
    community.set_rule(key="arc.approvals_required", value="3", citation="Decl §9.3", actor=w["b1"])
    services.refer_if_short(req, REVIEW)
    req.refresh_from_db()
    assert req.referred_stage == REVIEW
    # After: the committee members still, and the board members at the meeting.
    assert len(_vote_items(w["r1"], req)) == 1
    assert len(_vote_items(both, req)) == 1  # one item, as a committee member
    assert len(_vote_items(w["b1"], req)) == 1
    services.decide(req, outcome=ArcState.APPROVED, actor=w["r1"])
    assert not _vote_items(w["r1"], req)


# --- 3. Removing a file from the draft --------------------------------------------------------


def _draft(w):  # noqa: F811
    req = services.create_request(
        lot=w["lot"], title="Rear fence", description="4 ft black", actor=w["owner"]
    )
    wrong = attach(req, pdf("wrong.pdf"), actor=w["owner"])
    right = attach(req, pdf("plans.pdf"), actor=w["owner"])
    return req, wrong, right


def test_the_applicant_removes_a_file_from_the_draft(client, w):  # noqa: F811
    req, wrong, _right = _draft(w)
    page = _page(client, w["owner"], req)
    assert reverse("arc_file_remove", args=[req.pk, wrong.pk]) in page
    response = client.post(reverse("arc_file_remove", args=[req.pk, wrong.pk]))
    assert response.status_code == 302 and "#arc-files" in response["Location"]
    removal = ArcFileRemoval.objects.get()
    assert removal.attachment_id == wrong.pk and removal.removed_by_id == w["owner"].pk
    assert AuditEvent.objects.filter(action="arc.file_removed").count() == 1
    page = _page(client, w["owner"], req)
    files = page.split('data-testid="arc-files"')[1].split("</section>")[0]
    assert "plans.pdf" in files and "Removed from the draft (1)" in files
    assert reverse("arc_file", args=[req.pk, wrong.pk]) not in files
    # The file itself is kept (attachments are append-only).
    assert attachments_for(req).filter(pk=wrong.pk).exists()
    with pytest.raises(AppendOnlyError):
        removal.delete()
    # Removing it twice is refused.
    with pytest.raises(services.ArcError):
        services.remove_file(req, wrong.pk, actor=w["owner"])


def test_only_the_applicant_and_only_in_draft(client, w):  # noqa: F811
    req, wrong, _right = _draft(w)
    for who in (w["manager"], w["b1"], w["r1"]):
        with pytest.raises(services.ArcError):
            services.remove_file(req, wrong.pk, actor=who)
    services.ARC.apply(req, "submit", actor=w["owner"])
    req.refresh_from_db()
    with pytest.raises(services.ArcError, match="draft"):
        services.remove_file(req, wrong.pk, actor=w["owner"])
    page = _page(client, w["owner"], req)
    assert 'data-testid="arc-file-remove"' not in page
    assert not ArcFileRemoval.objects.exists()


def test_a_removed_file_is_not_shown_to_neighbors(client, nw):  # noqa: F811
    req = nw["req"]
    wrong = attach(req, pdf("wrong.pdf"), actor=nw["applicant"])
    services.remove_file(req, wrong.pk, actor=nw["applicant"])
    signoffs.prepare_signoffs(req, actor=nw["applicant"])
    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(state="neighbors")
    req.refresh_from_db()
    signoffs.send_signoffs(req, actor=nw["applicant"])
    with system_access("t"):
        signoff = SignoffRequest.objects.get(arc_request=req, lot=nw["portal_lot"])
    client.force_login(nw["neighbor"])
    page = client.get(reverse("signoff_detail", args=[signoff.pk])).content.decode()
    assert "plans.pdf" in page and "wrong.pdf" not in page
    response = client.get(reverse("signoff_file", args=[signoff.pk, wrong.pk]))
    assert response.status_code == 404


# --- 2. The upload error beside the upload ----------------------------------------------------


def test_a_refused_upload_shows_its_error_beside_the_upload(client, w):  # noqa: F811
    from django.core.files.uploadedfile import SimpleUploadedFile

    req, _wrong, _right = _draft(w)
    client.force_login(w["owner"])
    bad = SimpleUploadedFile("notes.txt", b"just text", content_type="text/plain")
    response = client.post(reverse("arc_attach", args=[req.pk]), {"file": bad, "back": "add-files"})
    assert response["Location"].endswith("#add-files")
    page = client.get(response["Location"]).content.decode()
    steps = page.split('id="add-files"')[1].split("</li>")[0]
    assert 'data-testid="upload-error-upload-files"' in steps
    # The summary at the top stays.
    assert page.index('class="messages"') < page.index('id="add-files"')


def test_a_refused_permit_upload_shows_beside_the_permit_upload(client, w):  # noqa: F811
    from django.core.files.uploadedfile import SimpleUploadedFile

    req = in_review(w)
    with system_access("t"):
        ArcRequest.objects.filter(pk=req.pk).update(state=ArcState.APPROVED_PENDING_PERMIT)
    client.force_login(w["owner"])
    bad = SimpleUploadedFile("permit.txt", b"just text", content_type="text/plain")
    response = client.post(reverse("arc_permit", args=[req.pk]), {"file": bad})
    assert response["Location"].endswith("#permit")
    page = client.get(response["Location"]).content.decode()
    section = page.split('data-testid="arc-permit-section"')[1].split("</section>")[0]
    assert 'data-testid="upload-error-upload-permit"' in section


# --- 4. The acknowledgments card's action row; chips -------------------------------------------


def test_the_acknowledgment_actions_are_one_row(client, nw):  # noqa: F811
    req = nw["req"]
    signoffs.prepare_signoffs(req, actor=nw["applicant"])
    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(state="neighbors")
    req.refresh_from_db()
    client.force_login(nw["board"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    row = page.split('data-testid="signoff-actions"')[1].split("</p>")[0]
    assert 'class="decide-row signoff-actions"' in page
    for testid in ("signoff-send-email", "send-mail"):
        assert f'data-testid="{testid}"' in row
    assert "Print a paper form" in row
    assert 'data-testid="send-email"' not in page  # the form is never emailed to the applicant
    css = Path("static/css/site.css").read_text()
    assert ".decide-row > .send-document, .decide-row > .send-document > .actions" in css


def test_status_chips_never_wrap():
    css = Path("static/css/site.css").read_text()
    # One exception: a phone whose reader set the browser's text to about double (0.207.0).
    start = css.index("@media (max-width: 17rem) {")
    css = css[:start] + css[css.index("\n}\n", start) :]
    for line in css.splitlines():
        if re.search(r"\.(status|badge)\b[^{]*\{[^}]*white-space: normal", line):
            pytest.fail(f"a chip may wrap: {line}")


# --- 6 and 5. Asking the neighbors -------------------------------------------------------------


def _neighbors_state(nw):  # noqa: F811
    req = nw["req"]
    signoffs.prepare_signoffs(req, actor=nw["applicant"])
    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(state="neighbors")
    req.refresh_from_db()
    return req


def test_a_neighbor_added_later_is_asked_at_once(client, nw, django_capture_on_commit_callbacks):  # noqa: F811
    req = _neighbors_state(nw)
    extra = make_member(lots=[nw["far_lot"]])
    client.force_login(nw["board"])
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        client.post(
            reverse("arc_signoff_action", args=[req.pk, "add_lot"]),
            {"lot": nw["far_lot"].legal_label},
        )
    with system_access("t"):
        row = SignoffRequest.objects.get(arc_request=req, lot=nw["far_lot"])
    assert row.sent_at is not None and row.state == SignoffState.PENDING
    # Every owner of the added home with a login (the fixture's outsider too).
    assert {a for m in mail.outbox for a in m.to} == {extra.email, nw["outsider"].email}
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert "not asked yet" not in page.split(nw["far_lot"].label)[1].split("</li>")[0]


def test_send_by_email_asks_the_waiting_neighbors(client, nw, django_capture_on_commit_callbacks):  # noqa: F811
    req = _neighbors_state(nw)
    client.force_login(nw["board"])
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        client.post(reverse("arc_signoff_action", args=[req.pk, "send"]))
    assert [m.to for m in mail.outbox] == [[nw["neighbor"].email]]
    with system_access("t"):
        rows = list(SignoffRequest.objects.filter(arc_request=req))
    assert rows and all(r.sent_at for r in rows)  # the paper neighbor counts as asked too
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert "not asked yet" not in page


def test_send_by_mail_goes_to_the_neighbors_and_marks_them_asked(nw):  # noqa: F811
    from comms import document_send
    from comms.models import Mailing

    req = _neighbors_state(nw)
    doc = document_send.load("arc_signoff_form", str(req.pk), nw["board"])
    assert not doc.email_ok
    with system_access("t"):
        applicant_person = req.applicant_id
    assert applicant_person not in doc.people
    groups = document_send.mail_groups(doc)
    assert {g["lot"].pk for g in groups} <= {nw["portal_lot"].pk, nw["paper_lot"].pk}
    assert groups
    result = document_send.send("arc_signoff_form", str(req.pk), channel="mail", actor=nw["board"])
    assert result["letters"] == len(groups)
    with system_access("t"):
        mailing = Mailing.objects.get(pk=result["mailing_id"])
        asked = SignoffRequest.objects.filter(arc_request=req, lot__in=[g["lot"] for g in groups])
        # 0.88.0 review (C-N1): asked once the mailing is mailed, not when queued.
        assert not any(r.sent_at for r in asked)
    from django.utils import timezone

    from comms import papermail

    papermail.record_mailed(mailing, actor=nw["board"], mailed_on=timezone.localdate())
    with system_access("t"):
        assert all(r.sent_at for r in asked.all())


def test_the_neighbor_email_is_warm_and_complete(nw, django_capture_on_commit_callbacks):  # noqa: F811
    req = _neighbors_state(nw)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        signoffs.send_signoffs(req, actor=nw["applicant"])
    message = mail.outbox[0]
    body = message.body
    assert message.subject.endswith(single(req))
    assert body.startswith(f"Hello {nw['neighbor'].person.display_name},")
    for words in (
        "Architectural Review Committee (ARC)",  # who is asking
        "planning a change to the outside of their home",  # why they get it
        "You were asked because you live next door",
        "Read the project description and look at the plans",  # what is expected
        "whether you have any concerns",
        "The committee makes the decision; neighbors don't approve or reject",
        "Please respond by",  # the deadline
        "The quickest way is online",
        "A printed acknowledgment form is available",
    ):
        assert words in body, words
    link = reverse(
        "signoff_detail",
        args=[SignoffRequest.objects.unscoped("t").get(arc_request=req, lot=nw["portal_lot"]).pk],
    )
    assert link in body
    assert message.portal_buttons == {link_url(body): signoffs.REVIEW_BUTTON}


def single(req):
    from core.text import single_line

    with system_access("t"):
        return single_line(req.lot.street_address)


def link_url(body):
    return next(line for line in body.splitlines() if line.startswith("http"))


# --- Coordinator, owner 2026-12-08: ask for a reviewer first; 1 allowed; why not ------------------


def test_a_short_review_asks_for_a_reviewer_first_then_refers_near_the_deadline(w):  # noqa: F811
    from django.core.exceptions import PermissionDenied

    from arc.tests.test_two_votes_send_back import near_deadline

    req = _short_committee(w, near=False)
    # Early: the lone reviewer's vote waits; nothing goes to the board meeting.
    pending = services.decide(req, outcome=ArcState.APPROVED, actor=w["r1"])
    assert not pending and (pending.have, pending.need) == (1, 2)
    req.refresh_from_db()
    assert not req.referred_stage and req.reviewer_short_since is not None
    assert services.refer_short_requests() == 0
    assert AuditEvent.objects.filter(action="arc.reviewer_shortfall").count() == 1
    titles = [i.title for i in items_for(w["b1"])]
    assert f"ARC request #{req.pk} needs another reviewer (1 of 2 eligible)" in titles
    with pytest.raises(PermissionDenied):  # the board does not vote yet
        services.decide(req, outcome=ArcState.APPROVED, at_meeting="Minutes", actor=w["b1"])
    # Near the deadline and still short: the board meeting, once.
    near_deadline(req)
    assert services.refer_short_requests() == 1
    req.refresh_from_db()
    assert req.referred_stage == REVIEW
    assert AuditEvent.objects.filter(action="arc.referred_to_meeting").count() == 1
    # The reviewer's vote stands, without a citation; a board vote at the meeting decides.
    decision = services.decide(
        req, outcome=ArcState.APPROVED, at_meeting="Minutes item 2", actor=w["b1"]
    )
    assert decision and sorted(decision.agreed_by) == sorted([w["r1"].pk, w["b1"].pk])


def test_never_referred_on_the_day_the_review_starts(w):  # noqa: F811
    import datetime

    from django.utils import timezone

    community.set_rule(key="arc.review_days", value="1", citation="Decl §9.3", actor=w["b1"])
    req = _short_committee(w, near=False)
    today = timezone.localdate()
    assert req.review_due_on == today + datetime.timedelta(days=1)
    assert services.referral_date(req) == today + datetime.timedelta(days=1)
    assert services.refer_short_requests() == 0
    req.refresh_from_db()
    assert not req.referred_stage


def test_the_referral_day_counts_business_days(w):  # noqa: F811
    import datetime

    req = in_review(w)
    req.review_due_on = datetime.date(2027, 3, 15)  # a Monday
    req.complete_at = None
    assert services.referral_date(req) == datetime.date(2027, 3, 8)  # five weekdays before
    community.set_rule(
        key="arc.refer_days_before_deadline", value="2", citation="Board 2026-12", actor=w["b1"]
    )
    assert services.referral_date(req) == datetime.date(2027, 3, 11)


def test_an_appointed_reviewer_cancels_the_pending_referral(w):  # noqa: F811
    from django.utils import timezone

    from arc.tests.test_two_votes_send_back import near_deadline
    from community.models import AppointedBy
    from core.policy import SYSTEM

    req = _short_committee(w, near=False)
    assert services.refer_short_requests() == 0
    req.refresh_from_db()
    assert req.reviewer_short_since is not None
    newcomer = make_member()
    community.grant_role(
        person=newcomer.person,
        role=Role.ARC_REVIEWER,
        start_date=timezone.localdate(),
        appointed_by=AppointedBy.BOARD,
        actor=SYSTEM,
    )
    near_deadline(req)
    assert services.refer_short_requests() == 0  # enough again: nothing goes to the board
    req.refresh_from_db()
    assert req.reviewer_short_since is None and not req.referred_stage
    assert AuditEvent.objects.filter(action="arc.referral_cancelled").count() == 1
    assert not [i for i in items_for(w["b1"]) if "needs another reviewer" in i.title]


def test_one_approval_required_lets_one_member_decide_with_a_warning(w):  # noqa: F811
    from community.models import GoverningRule
    from community.rules import REGISTRY
    from core.scoping import system_access

    assert REGISTRY["arc.approvals_required"].minimum == 1
    assert "decides alone" in REGISTRY["arc.approvals_required"].help
    with system_access("t"):  # the agreed state (lowering is a loosening, core.rule_guard)
        GoverningRule.objects.update_or_create(
            key="arc.approvals_required", defaults={"value": "1", "citation": "ARC charter §3"}
        )
    req = _short_committee(w, near=False)
    decision = services.decide(req, outcome=ArcState.APPROVED, actor=w["r1"])
    assert decision and decision.agreed_by == [w["r1"].pk]
    req.refresh_from_db()
    assert not req.referred_stage


def test_the_panel_says_why_the_applicant_cannot_vote(client, w):  # noqa: F811
    from community.tests.factories import LotFactory

    own_lot = LotFactory()
    member = make_member(lots=[own_lot], roles=[Role.ARC_REVIEWER])
    req = in_review(w, lot=own_lot, owner=member)
    panel = _panel(_page(client, w["b1"], req))
    who = panel.split('data-testid="who-votes"')[1].split("</ul>")[0]
    assert "Recused: the applicant" in who
    assert services.recusal_reason(w["r1"], req) == ""
