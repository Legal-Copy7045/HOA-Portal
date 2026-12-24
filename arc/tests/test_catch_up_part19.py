"""CodeRabbit sweep, architectural requests: a neighbor asked again after a change has a new
round of reminders and a new deadline; a manual reminder never gives more time; a form taken
off the request is not read; an appeal can be approved with conditions; a vote changed at the
board meeting counts; a renamed project type keeps its permit rule; the emails that return a
request are tried again."""

import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

import pytest
import time_machine
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from arc import completion, notify, services, signoffs
from arc.models import (
    ArcFileRemoval,
    ArcRequest,
    ArcState,
    CompletionReminder,
    DecisionVote,
    ScanReading,
    SignoffLapse,
    SignoffProposal,
    SignoffReminder,
    SignoffRequest,
    SignoffState,
)
from arc.tests import test_owner_completes_0108, test_signoff_deadlines, test_two_votes_send_back
from comms import after_commit, bounces
from comms.models import AfterCommitSend, OutgoingEmail
from core.policy import SYSTEM
from core.scoping import system_access
from documents.attachments import attach
from documents.tests.helpers import pdf

pytestmark = pytest.mark.django_db

neighbors = test_signoff_deadlines.w  # a request waiting for two neighbors, one on paper
w = test_two_votes_send_back.w
DEADLINE = test_signoff_deadlines.DEADLINE
_day = test_signoff_deadlines._day


def _rows(req):
    with system_access("t"):
        return list(SignoffRequest.objects.filter(arc_request=req).order_by("pk"))


# --- Neighbors ----------------------------------------------------------------------------------


def test_neighbors_asked_again_get_their_own_reminders_and_deadline(neighbors):
    req = neighbors["req"]
    for days in (7, 2):
        with _day(DEADLINE - datetime.timedelta(days=days)):
            signoffs.run_deadlines()
    with _day(DEADLINE + datetime.timedelta(days=1)):
        assert signoffs.run_deadlines()["lapsed"] == 2
    # The committee sends it back; the change affects the neighbors: asked afresh.
    again = datetime.datetime(2027, 5, 3, 15, tzinfo=datetime.UTC)
    with system_access("t"):
        services._ask_neighbors_again(req)
        assert {r.ask_round for r in _rows(req)} == {2}
        ArcRequest.objects.filter(pk=req.pk).update(state=ArcState.NEIGHBORS)
        SignoffRequest.objects.filter(arc_request=req).update(sent_at=again)
    req.refresh_from_db()
    assert not any(r.lapse_record or r.reminder_count for r in signoffs.summary(req)["rows"])
    due = datetime.date(2027, 5, 17)
    with _day(due - datetime.timedelta(days=7)):
        assert signoffs.run_deadlines() == {"email": 1, "paper": 1, "lapsed": 0}
        assert len(signoffs.paper_reminders(req)) == 1  # this round's only
    with _day(due + datetime.timedelta(days=1)):
        assert signoffs.run_deadlines()["lapsed"] == 2  # was an IntegrityError
    with system_access("t"):
        left = neighbors["left"]
        assert list(left.lapses.order_by("ask_round").values_list("ask_round", "reminders")) == [
            (1, 2),
            (2, 1),
        ]
        assert SignoffReminder.objects.filter(signoff=left).count() == 3  # the first stay
    req.refresh_from_db()
    assert req.state == ArcState.SUBMITTED


def test_one_requests_failure_never_stops_the_other_deadlines(neighbors):
    req = neighbors["req"]
    with system_access("t"):
        other = ArcRequest.objects.create(
            lot=req.lot, applicant=req.applicant, title="Shed", state=ArcState.NEIGHBORS
        )
        # The one that fails comes first.
        ArcRequest.objects.filter(pk=other.pk).update(
            created_at=req.created_at + datetime.timedelta(days=1)
        )
    seen = []
    real = signoffs._run_deadline

    def flaky(r, *args):
        seen.append(r.pk)
        if r.pk == other.pk:
            raise RuntimeError("broken")
        return real(r, *args)

    with (
        _day(DEADLINE + datetime.timedelta(days=1)),
        mock.patch.object(signoffs, "_run_deadline", flaky),
        pytest.raises(RuntimeError),  # the job still shows as failed
    ):
        signoffs.run_deadlines()
    assert seen == [other.pk, req.pk]
    with system_access("t"):
        assert SignoffLapse.objects.filter(signoff__arc_request=req).count() == 2


def test_a_reminder_by_hand_never_moves_the_deadline(neighbors):
    req, left = neighbors["req"], neighbors["left"]
    with _day(datetime.date(2027, 3, 8)):
        assert signoffs.send_signoffs(req, actor=neighbors["applicant"])["portal"] == 1
        left.refresh_from_db()
        assert timezone.localdate(left.last_emailed_at) == datetime.date(2027, 3, 8)
        assert signoffs.respond_by(left) == DEADLINE == signoffs.deadline(req)
        # The three days between two emails count from the reminder.
        assert signoffs.send_signoffs(req, actor=neighbors["applicant"])["recent"] == 1
        assert signoffs.next_reminder_at([left]) == left.last_emailed_at + datetime.timedelta(
            days=3
        )


def _reading(neighbors):
    from arc.signoff_views import SIGNED_FORM_LABELS

    req = neighbors["req"]
    form = attach(req, pdf("signed.pdf"), actor=neighbors["board"], label=SIGNED_FORM_LABELS[0])
    with system_access("t"):
        reading = ScanReading.objects.create(
            arc_request=req, attachment_id=form.pk, requested_by=neighbors["board"]
        )
    return req, form, reading


def _remove(req, form, who):
    with system_access("t"):
        ArcFileRemoval.objects.create(request=req, attachment=form, removed_by=who)


def test_a_form_taken_off_the_request_is_not_read(neighbors):
    req, form, reading = _reading(neighbors)
    _remove(req, form, neighbors["applicant"])
    with mock.patch("core.ai.read_signed_form") as read:
        assert signoffs.run_reading(reading) == 0
    assert not read.called
    reading.refresh_from_db()
    assert reading.state == "failed" and reading.error == "File not available"


def test_a_form_taken_off_after_it_was_read_confirms_nothing(neighbors):
    req, form, reading = _reading(neighbors)
    with system_access("t"):
        proposal = SignoffProposal.objects.create(
            reading=reading,
            signoff=neighbors["right"],
            signer_name="Morgan Neighbor",
            position=SignoffState.ACKNOWLEDGED,
            confidence=95,
        )
    _remove(req, form, neighbors["applicant"])
    with pytest.raises(signoffs.SignoffError, match="removed from the request"):
        signoffs.confirm_proposal(proposal, actor=SYSTEM)
    neighbors["right"].refresh_from_db()
    assert neighbors["right"].state == SignoffState.PENDING
    # Nor is it offered on the request's page.
    from arc.signoff_views import panel_context

    shown = panel_context(neighbors["board"], req)
    assert not shown["signoff_proposals"].exists() and not shown["signoff_forms"].exists()


def test_neighbors_asked_again_before_the_release_start_in_their_second_round(neighbors):
    from importlib import import_module

    from django.apps import apps

    left, right = neighbors["left"], neighbors["right"]
    now = timezone.now()
    with system_access("t"):
        SignoffRequest.objects.filter(pk__in=[left.pk, right.pk]).update(sent_at=now)
        SignoffReminder.objects.create(
            signoff=right, number=1, channel="paper", sent_at=now + datetime.timedelta(days=1)
        )
        step = import_module("arc.migrations.0026_neighbors_asked_again").second_round
        step(apps, None)
        assert {r.ask_round for r in _rows(neighbors["req"])} == {1}
        SignoffLapse.objects.create(signoff=left, reminders=2, deadline=now.date())
        SignoffReminder.objects.create(
            signoff=right, number=2, channel="paper", sent_at=now - datetime.timedelta(days=30)
        )
        step(apps, None)
        assert {r.ask_round for r in _rows(neighbors["req"])} == {2}
        # Reminded, then the project changed, and the new request has not gone out yet.
        SignoffRequest.objects.filter(pk=right.pk).update(sent_at=None, ask_round=1)
        step(apps, None)
        assert {r.ask_round for r in _rows(neighbors["req"])} == {2}


# --- Decisions ----------------------------------------------------------------------------------


def _appealed(w):
    return test_two_votes_send_back._denied(w, [w["r1"], w["r2"]])


def test_an_appeal_can_be_approved_with_conditions(w, client):
    req = _appealed(w)
    client.force_login(w["b1"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    form = page.split('data-testid="arc-vote-form"')[1].split("</section>")[0]
    assert 'data-show-if="outcome=approved_with_conditions"' in form
    data = {
        "outcome": ArcState.APPROVED_WITH_CONDITIONS,
        "reasons": "Lower now",
        "citation": "Declaration §9.5",
        "conditions": "No higher than 4 ft",
    }
    client.post(reverse("arc_decide", args=[req.pk, "appeal"]), data)
    vote = DecisionVote.objects.get(request=req, stage="appeal")
    assert vote.conditions == "No higher than 4 ft"
    # Other conditions are not the same decision.
    common = {k: v for k, v in data.items() if k != "conditions"}
    waiting = services.decide_appeal(req, conditions="Painted black", actor=w["b2"], **common)
    assert not waiting and waiting.conditions_differ
    decision = services.decide_appeal(
        req, conditions="no higher than 4 ft", actor=w["b2"], **common
    )
    assert decision and decision.conditions.lower() == "no higher than 4 ft"


def test_conditions_typed_and_hidden_again_never_reach_a_plain_approval(w):
    req = _appealed(w)
    services.decide_appeal(
        req, outcome=ArcState.APPROVED, reasons="ok", conditions="left over", actor=w["b1"]
    )
    assert DecisionVote.objects.get(request=req, stage="appeal").conditions == ""


def _at_the_meeting(req, w, outcome, voters, **kw):
    return services.record_board_meeting_votes(
        req,
        outcome=outcome,
        reasons="Discussed",
        at_meeting="Minutes item 4",
        voter_ids=[w[v].pk for v in voters],
        actor=w["b1"],
        **kw,
    )


def test_a_member_who_changed_their_mind_at_the_meeting_is_counted(w):
    req = _appealed(w)
    services.decide_appeal(req, outcome=ArcState.APPROVED, reasons="ok", actor=w["b1"])
    with system_access("t"):
        ArcRequest.objects.filter(pk=req.pk).update(referred_stage="appeal")
    req.refresh_from_db()
    with mock.patch.object(services, "_default_citation", return_value="Declaration §9.5"):
        decision = _at_the_meeting(req, w, ArcState.DENIED, ["b1", "b2"])
    assert decision and decision.outcome == ArcState.DENIED
    assert sorted(decision.agreed_by) == sorted([w["b1"].pk, w["b2"].pk])
    votes = DecisionVote.objects.filter(request=req, stage="appeal")
    assert votes.filter(voter=w["b1"]).count() == 2  # the earlier vote stays on record


def test_a_request_sent_back_by_the_meeting_is_done(w):
    """Returned to the owner is no Decision, but it is not "not enough votes" either."""
    req = test_two_votes_send_back.in_review(w)
    with system_access("t"):
        ArcRequest.objects.filter(pk=req.pk).update(referred_stage="review")
    req.refresh_from_db()
    result = _at_the_meeting(req, w, services.SEND_BACK, ["b1", "b2"])
    assert not result and result.applied
    req.refresh_from_db()
    assert req.state == ArcState.CHANGES_REQUESTED
    assert not services.Pending("approved", 1, 2).applied


# --- Project types ------------------------------------------------------------------------------


def _type(w, name, project_type=None, **kw):
    return services.save_project_type(name=name, project_type=project_type, actor=w["b1"], **kw)


def test_a_renamed_type_keeps_its_permit_rule_for_older_requests(w):
    kind = _type(w, "Garden shed", permit_rule="always")
    req = ArcRequest(lot=w["lot"], title="Shed", project_types=["Garden shed"])
    assert services.permit_summary(req).required
    kind = _type(w, "Outbuilding", kind, permit_rule="always")
    kind = _type(w, "Small building", kind, permit_rule="always")
    assert kind.former_names == ["Garden shed", "Outbuilding"]
    assert services.permit_summary(req).required  # was lost with the name
    assert services.project_type_named("Garden shed") == kind  # the board packet's citation too
    # A new type that takes the old name has its own rule, also when it has none.
    _type(w, "Garden shed")
    assert not services.permit_summary(req).required
    # Back to an earlier name: it is not a former one any more.
    kind = _type(w, "Outbuilding", kind, permit_rule="always")
    assert kind.former_names == ["Garden shed", "Small building"]


def test_a_renamed_types_size_and_tagged_permit_still_count(w):
    ruled = {"permit_rule": "above_size", "permit_threshold": Decimal("144")}
    ruled["permit_unit"] = "sq ft"
    kind = _type(w, "Garden shed", **ruled)
    req = ArcRequest(lot=w["lot"], title="Shed", project_types=["Garden shed"])
    req.project_sizes = {"Garden shed": "100"}
    _type(w, "Outbuilding", kind, **ruled)
    assert not services.permit_required_kinds(req)  # its size is read under its old name
    req.project_sizes = {"Garden shed": "200"}
    assert services.permit_required_kinds(req) == ["Garden shed"]
    permit = SimpleNamespace(label=services.permit_label("Garden shed"))
    assert services.permit_gap(req, files=[permit]) == []
    assert services.project_type_named("Outbuilding").name == "Outbuilding"


def test_a_name_two_types_had_is_read_the_same_way_everywhere(w):
    first = _type(w, "Shed", permit_rule="always")
    first = _type(w, "Annex", first, permit_rule="always")
    second = _type(w, "Shed", permit_rule="always")
    _type(w, "Barn", second, permit_rule="always")
    assert services.permit_rules()["Shed"].pk == services.project_type_named("Shed").pk == first.pk


# --- Emails -------------------------------------------------------------------------------------


def _returned(w, capture):
    req = test_two_votes_send_back.in_review(w)
    with capture(execute=True):
        for who in ("r1", "r2"):
            test_two_votes_send_back._send_back(req, w[who])
    return req


def test_the_changes_email_is_tried_again_and_only_where_it_failed(
    w, django_capture_on_commit_callbacks
):
    down = mock.Mock(side_effect=OSError("mail is down"))
    with mock.patch("arc.notify.send_mail", down):
        req = _returned(w, django_capture_on_commit_callbacks)
    send = AfterCommitSend.objects.get(kind=AfterCommitSend.ARC_CHANGES)
    assert send.target_id == req.pk and not send.attempts.filter(done=True).exists()
    mail.outbox.clear()
    tried = []
    real = notify.send_mail

    def second_fails(subject, body, sender, to):
        tried.append(to[0])
        if to[0].startswith("second"):
            raise OSError("no")
        return real(subject, body, sender, to)

    both = [w["owner"].email, "second@example.test"]
    with (
        mock.patch("arc.notify._addresses", return_value=both),
        mock.patch("arc.notify.send_mail", second_fails),
    ):
        assert not after_commit.run(send.pk)
    assert tried == both and [m.to for m in mail.outbox] == [[both[0]]]
    # The mail service's record of the one that went (comms.delivery): inside a test's
    # transaction the attempt takes its own back.
    with system_access("t"):
        OutgoingEmail.objects.create(
            ref="t-1",
            provider="smtp",
            about=f"arc_return:{send.pk}",
            address_hash=bounces.address_hash(both[0]),
            sent_at=timezone.now(),
        )
    with mock.patch("arc.notify._addresses", return_value=both):
        assert after_commit.run(send.pk)
    assert [m.to for m in mail.outbox] == [[both[0]], [both[1]]]  # nobody twice


def test_the_email_is_not_sent_late_once_the_owner_has_answered(
    w, django_capture_on_commit_callbacks
):
    with mock.patch("arc.notify.send_mail", side_effect=OSError("mail is down")):
        req = _returned(w, django_capture_on_commit_callbacks)
    send = AfterCommitSend.objects.get(kind=AfterCommitSend.ARC_CHANGES)
    req.refresh_from_db()
    services.resubmit(req, actor=w["owner"])
    mail.outbox.clear()
    assert after_commit.run(send.pk) and mail.outbox == []


def test_the_returned_requests_email_keeps_the_recusal_on_the_sent_list(
    w, django_capture_on_commit_callbacks
):
    """Its tag names the send, not the request: the list still finds the request."""
    from comms import sends, testmail

    req = _returned(w, django_capture_on_commit_callbacks)
    send = AfterCommitSend.objects.get(kind=AfterCommitSend.ARC_CHANGES)
    key = f"{notify.RETURN_ABOUT}:{send.pk}"

    def seen(user):
        row = sends.Send(
            channel="email",
            at=timezone.now(),
            what="Email",
            about="ARC request",
            to="Someone",
            by="",
            service="",
            reference="",
            state=sends.WAITING,
            label="Waiting",
            about_key=key,
            subject="Changes requested: Deck",
        )
        return sends.withhold(user, [row])[0]

    own = seen(w["owner"])  # the applicant's own matter, whatever else they may see
    assert own.about == sends.RECUSED_WORDS and not (own.subject or own.to)
    assert seen(w["r1"]).subject == "Changes requested: Deck"
    model, path = testmail.ABOUT_ITEMS[notify.RETURN_ABOUT]
    assert testmail.creator_user_id(model, send.pk, path) == testmail.creator_user_id(
        "arc.ArcRequest", req.pk
    )
    assert sends.about_words(key) == "ARC request"


def test_a_completion_reminder_that_failed_is_tried_again(w):
    completes = test_owner_completes_0108
    req = test_two_votes_send_back.in_review(w)
    for who in ("r1", "r2"):
        test_two_votes_send_back._approve(req, w[who])
    mail.outbox.clear()
    real = completion.send_mail
    with completes._at(95):
        with mock.patch("arc.completion.send_mail", side_effect=OSError("down")):
            assert completion.run_reminders() == 0
        assert not CompletionReminder.objects.filter(request=req).exists()

        def first_fails(subject, body, sender, to):
            if to[0].startswith("first"):
                raise OSError("no")
            return real(subject, body, sender, to)

        both = ["first@example.test", w["owner"].email]
        with (
            mock.patch("arc.completion._addresses", return_value=both),
            mock.patch("arc.completion.send_mail", first_fails),
        ):
            assert completion.run_reminders() == 1
            assert completion.run_reminders() == 0  # nobody gets it twice
    assert [m.to for m in mail.outbox] == [[w["owner"].email]]


def test_a_completion_reminder_is_tried_again_only_where_it_failed(w):
    """#558 item 4: one address of two failed, and nobody was told the second time."""
    req = test_two_votes_send_back.in_review(w)
    for who in ("r1", "r2"):
        test_two_votes_send_back._approve(req, w[who])
    mail.outbox.clear()
    real, works = completion.send_mail, []

    def second_fails(subject, body, sender, to):
        if to[0].startswith("second") and not works:
            raise OSError("no")
        with system_access("t"):  # the mail service's record (comms.delivery)
            OutgoingEmail.objects.create(
                ref=f"t-{len(mail.outbox)}",
                provider="smtp",
                about=f"{completion.ABOUT}:{req.pk}",
                address_hash=bounces.address_hash(to[0]),
                sent_at=timezone.now(),
            )
        return real(subject, body, sender, to)

    both = [w["owner"].email, "second@example.test"]
    due = completion.first_reminder_on(req)
    noon = timezone.make_aware(datetime.datetime.combine(due, datetime.time(12)))

    def run(days):
        with (
            time_machine.travel(noon + datetime.timedelta(days=days), tick=False),
            mock.patch("arc.completion._addresses", return_value=both),
            mock.patch("arc.completion.send_mail", second_fails),
        ):
            return completion.run_reminders()

    def kept():
        with system_access("t"):
            return list(CompletionReminder.objects.filter(request=req).values_list("emailed"))

    assert run(0) == 1 and run(1) == 0 and kept() == []  # the first is not told twice
    works.append(True)
    assert run(2) == 1 and kept() == [(2,)]
    assert run(3) == 0
    assert [m.to for m in mail.outbox] == [[both[0]], [both[1]]]
    # The next one, three months later, goes to both; an address that never works ends it
    # after a few days, so the one after that is not put off.
    works.clear()
    with system_access("t"):
        days = (completion.next_reminder_on(req) - due).days
    assert run(days) == 1 and run(days + 2) == 0 and kept() == [(2,)]
    assert run(days + completion.TRY_AGAIN_DAYS) == 0 and kept() == [(2,), (1,)]


def test_a_completion_reminder_the_message_hold_kept_is_made_once(w):
    req = test_two_votes_send_back.in_review(w)
    for who in ("r1", "r2"):
        test_two_votes_send_back._approve(req, w[who])
    # The hold keeps the email: accepted for nobody, without an error.
    with (
        test_owner_completes_0108._at(95),
        mock.patch("arc.completion.send_mail", return_value=0) as kept,
    ):
        assert completion.run_reminders() == 0
        assert completion.run_reminders() == 0
    assert kept.call_count == 1
    assert CompletionReminder.objects.get(request=req).emailed == 0


def test_what_someone_waits_for_is_tried_for_a_day():
    for kind in (AfterCommitSend.MINUTES, AfterCommitSend.ARC_CHANGES, AfterCommitSend.ARC_PERMIT):
        assert after_commit.LONG_TRIES[kind] == 24


# --- What the paper copies and the new owners need (#558) -------------------------------------


@pytest.mark.parametrize("board", [False, True])
def test_a_new_owner_is_not_emailed_a_page_that_is_not_theirs(neighbors, client, board):
    """The home was sold after its owner was asked: the review page opens only for who owned it
    then, so the reminder goes to nobody new and the form on paper is offered."""
    from community import services as community
    from community.tests.factories import make_member

    req, left = neighbors["req"], neighbors["left"]
    with system_access("t"):
        before = signoffs._emails_for(left)
        assert before
        buyer = make_member(email="buyer@example.test", board=board)
        home = left.lot
    with _day(datetime.date(2027, 3, 10)):  # past the three days between two emails
        community.transfer_lot(
            lot=home,
            new_owners=[buyer.person],
            transfer_date=timezone.localdate(left.sent_at) + datetime.timedelta(days=1),
            actor=neighbors["board"],
        )
        with system_access("t"):
            assert buyer.pk in {o.person.user_id for o in signoffs._owners_of(home.pk)}
            assert signoffs._emails_for(left) == set()
        mail.outbox.clear()
        said = signoffs.send_signoffs(req, actor=neighbors["applicant"], only=[left.pk])
        assert said == {"portal": 0, "no_contact": 1, "recent": 0}
        assert not [m for m in mail.outbox if buyer.email in m.to]
        client.force_login(buyer)
        assert client.get(reverse("signoff_detail", args=[left.pk])).status_code == 404
