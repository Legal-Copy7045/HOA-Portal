"""Owner communications and the pre-launch message hold (0.83.0), walked as the
personas (owner decisions 2026-12-07; D173, D174; comms/owner_comms.py,
comms/mailhold.py, comms/paper_statements.py).

* One record, one approval: a notice is drafted by the manager or a board
  member and approved by a different board member; then each person gets it
  by their own choice, email or a paper letter, from the same record; a
  bounce queues the letter. Tenants, household members and former owners get
  neither.
* Paper not marked mailed reminds the board on day 3, then every 3 days, at
  most 3 times; My items keeps it.
* Monthly paper statements: paper homes with a balance owed (every paper home
  by option); routine, no approval; the print service stays a board click.
* A mailed announcement: the email carries the full text and a link (no
  attachment), paper homes get the letter, the portal offers a PDF.
* D174 (off by default): a notice emailed to one owner of a home counts for
  every owner of it; a bounce still sends a letter.
* D173: on the production stage, while the hold is on, only board members and
  sysadmins get messages; the rest is held and counted, never sent later;
  only a board member opens mail; testers play no part.
"""

import datetime
from unittest import mock

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

NOT_ON_A_DEED = ["tenant", "authorized", "view_only", "household_no_login", "former_owner"]
NON_DECIDERS = ["manager", "auditor", "sysadmin", "sole_owner", "committee_chair", "arc_reviewer"]


def _levy(world, title="Pond dredging (persona)"):
    from ledger import special_assessments

    return special_assessments.levy(
        title=title,
        purpose="Dredge the stormwater pond.",
        total_cents=4_400,
        due_dates=[timezone.localdate() + datetime.timedelta(days=30)],
        resolution_ref="R-2026-21 (persona)",
        vote_ref="Owners' vote 2026-11 (persona)",
        actor=world.user("president"),
    )


def _drafted(world, by="manager"):
    from ledger import special_assessments

    sa = _levy(world)
    return sa, special_assessments.draft_notice(sa, actor=world.user(by))


def _approve(world, comm, by, background_worker):
    from comms import owner_comms

    with background_worker():
        st = owner_comms.approve(comm, actor=world.user(by))
    return st


def _deliveries(comm):
    from comms.models import CommunicationDelivery
    from core.scoping import system_access

    with system_access("persona deliveries"):
        return list(CommunicationDelivery.objects.filter(communication=comm))


def _set_rule(key, value):
    from community import services
    from core.policy import SYSTEM

    services.set_rule(key=key, value=value, citation="Board resolution (persona)", actor=SYSTEM)


# --- Who sends a notice ------------------------------------------------------------------------


@pytest.mark.scenario("comms.approval")
@pytest.mark.parametrize("who", P.BOARD)
def test_the_writer_never_approves_their_own_notice(world, effects, who):
    """Where the board asks for a second person (D-ASK made one the start)."""
    from comms import owner_comms
    from core import approval_rules as ar

    ar._record(owner_comms.RULE, ar.APPROVERS, ar.OTHER, actor=None, how="persona")
    ar.forget()
    _sa, comm = _drafted(world, by=who)
    assert owner_comms.approval_refusal(comm, world.user(who))
    with pytest.raises(owner_comms.CommunicationError):
        owner_comms.approve(comm, actor=world.user(who))
    assert owner_comms.status(comm).state == owner_comms.WAITING
    assert not effects.mailings and not effects.emails
    assert effects.audit("owner_comm.drafted")


@pytest.mark.scenario("comms.approval")
@pytest.mark.parametrize("who", P.BOARD)
def test_a_board_member_sends_their_own_assessment_notice(
    world, as_, effects, background_worker, who
):
    """D-ASK (owner 2026-12-25): no second approval; the page asks with the counts first."""
    from comms import owner_comms

    _sa, comm = _drafted(world, by=who)
    client = as_(who)
    page = client.get(reverse("owner_communication", args=[comm.pk])).content.decode()
    assert 'data-send-word="SEND"' in page and "by printed mail" in page
    assert not effects.mailings and not effects.emails
    with background_worker():
        client.post(reverse("owner_communication_approve", args=[comm.pk]), {"send_check": "yes"})
    assert owner_comms.status(comm).state == owner_comms.SENT
    assert effects.audit("owner_comm.approved")[-1].actor_id == world.user(who).pk
    assert effects.letters_for("paper_no_login")


@pytest.mark.scenario("comms.approval")
@pytest.mark.parametrize("who", P.BOARD)
def test_a_different_board_member_approves_and_it_goes_out(world, effects, background_worker, who):
    from comms import owner_comms

    _sa, comm = _drafted(world, by="manager")
    st = _approve(world, comm, who, background_worker)
    assert st.state == owner_comms.SENT
    assert st.release.mailing_id, "paper letters are queued on Paper mail"
    approved = effects.audit("owner_comm.approved")
    assert approved and approved[-1].actor_id == world.user(who).pk
    assert effects.audit("owner_comm.released")


@pytest.mark.scenario("comms.approval")
@pytest.mark.parametrize("who", NON_DECIDERS)
def test_nobody_off_the_board_approves(world, as_, effects, who):
    from comms import owner_comms

    _sa, comm = _drafted(world, by="president")
    with pytest.raises(Exception):  # noqa: B017 - PermissionDenied or CommunicationError
        owner_comms.approve(comm, actor=world.user(who))
    response = as_(who).post(reverse("owner_communication_approve", args=[comm.pk]))
    assert response.status_code in (403, 404), f"{who}: {response.status_code}"
    assert owner_comms.status(comm).state == owner_comms.WAITING
    assert not effects.mailings


@pytest.mark.scenario("comms.approval")
@pytest.mark.parametrize("who", [*P.EMAIL_OWNERS, *P.PAPER_OWNERS, *NOT_ON_A_DEED])
def test_each_person_gets_the_approved_notice_one_way_from_one_record(
    world, effects, background_worker, who
):
    """Email for owners who chose it, a letter for every other owner, nothing
    for people not on a deed; each home's delivery is recorded."""
    _sa, comm = _drafted(world, by="manager")
    effects.mark()
    _approve(world, comm, "treasurer", background_worker)
    got = [m for m in effects.emailed(who) if comm.subject in m.subject]
    letters = effects.letters_for(who) if world[who].person else []
    rows = [r for r in _deliveries(comm) if r.person_id == world[who].person.pk]
    if who in P.EMAIL_OWNERS:
        assert got and not letters, f"{who}: {len(got)} emails, {len(letters)} letters"
        assert {r.channel for r in rows} == {"email"}
        assert got[0].body.startswith(comm.body)
    elif who in P.PAPER_OWNERS:
        assert not got and len(letters) == 1, f"{who}: {len(got)} emails, {len(letters)} letters"
        assert {r.channel for r in rows} == {"paper"}
        assert letters[0].body == comm.body  # the same words both ways
    else:
        assert not got and not letters and not rows, who


@pytest.mark.scenario("comms.approval", persona="manager")
def test_the_manager_drafts_the_meeting_notice_and_a_board_member_sends_it(
    world, effects, background_worker
):
    from comms import owner_comms
    from governance import services as governance

    meeting = governance.create_meeting(
        title="Annual meeting (persona)",
        kind="annual",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=40),
        agenda="1. Budget for next year",
        actor=world.user("secretary"),
    )
    comm = governance.draft_notice(meeting, actor=world.user("manager"))
    with pytest.raises(Exception):  # noqa: B017
        owner_comms.approve(comm, actor=world.user("manager"))
    meeting.refresh_from_db()
    assert meeting.notice_sent_at is None and not effects.emails
    st = _approve(world, comm, "secretary", background_worker)
    meeting.refresh_from_db()
    assert st.state == owner_comms.SENT and meeting.notice_sent_at is not None
    assert effects.mailings[-1].meeting_id == meeting.pk
    assert effects.letters_for("paper_owner") and effects.emailed("sole_owner")


@pytest.mark.scenario("comms.approval", persona="sole_owner")
def test_a_bounced_notice_email_queues_the_same_letter_once(world, effects, background_worker):
    from comms import owner_comms

    _sa, comm = _drafted(world, by="manager")
    _approve(world, comm, "treasurer", background_worker)
    effects.mark()
    person = world["sole_owner"].person.pk
    made = owner_comms.on_bounce(person, f"owner_comm:{comm.pk}")
    assert len(made) == 1
    letters = effects.letters_for("sole_owner")
    assert len(letters) == 1 and letters[0].body == comm.body
    assert any(r.reason == "bounced" for r in _deliveries(comm) if r.person_id == person)
    assert owner_comms.on_bounce(person, f"owner_comm:{comm.pk}") == []


# --- Paper reminders -------------------------------------------------------------------------


@pytest.mark.scenario("comms.paper_reminders")
@pytest.mark.parametrize("who", ["president", "manager"])
def test_unmailed_letters_remind_on_day_3_then_every_3_days_at_most_3(
    world, effects, background_worker, who
):
    from comms import owner_comms
    from core import my_items, request_cache

    _sa, comm = _drafted(world, by="manager")
    _approve(world, comm, "treasurer", background_worker)
    released_on = timezone.localdate()
    effects.mark()

    def run(days):
        # Local noon of the release day plus ``days``: the job counts calendar days
        # (timezone.localdate), so "now + N days + 1 hour" crossed midnight in the
        # last hour of the local day and counted a day early (found 2026-12-08).
        day = released_on + datetime.timedelta(days=days)
        noon = datetime.datetime.combine(day, datetime.time(12))
        return owner_comms.send_reminders(now=timezone.make_aware(noon))

    assert [run(d) for d in (1, 2)] == [0, 0]
    assert run(3) == 1
    assert [m for m in effects.emailed("president") if "paper letters not mailed" in m.subject]
    assert not [m for m in effects.emailed("sole_owner") if "paper letters" in m.subject]
    assert [run(d) for d in (4, 5, 6, 7, 8, 9)] == [0, 0, 1, 0, 0, 1]
    assert [run(d) for d in (12, 15, 30)] == [0, 0, 0]
    sent = effects.audit("owner_comm.reminder_sent")
    assert [e.metadata["number"] for e in sent] == [1, 2, 3]
    request_cache.forget()
    titles = [i.title for i in my_items.items_for(world.user(who))]
    assert any("Mail the paper letters" in t for t in titles), titles


@pytest.mark.scenario("comms.paper_reminders")
@pytest.mark.parametrize("who", ["sole_owner", "paper_owner", "tenant", "sysadmin"])
def test_the_paper_reminder_is_board_side_work_only(world, background_worker, who):
    from core import my_items, request_cache

    _sa, comm = _drafted(world, by="manager")
    _approve(world, comm, "treasurer", background_worker)
    request_cache.forget()
    titles = [i.title for i in my_items.items_for(world.user(who))]
    assert not any("Mail the paper letters" in t for t in titles), who


# --- Monthly paper statements ------------------------------------------------------------------


def _owe(world, key, cents=7_500):
    from core.policy import SYSTEM
    from ledger import services as ledger
    from ledger.models import EntryKind

    ledger.post_charge(
        lot=world[key].lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=cents,
        description="Key fob (persona)",
        actor=SYSTEM,
    )


def _credit(world, key, cents=5_000):
    from core.policy import SYSTEM
    from ledger import services as ledger

    ledger.record_payment(
        lot=world[key].lot,
        amount_cents=cents,
        received_on=timezone.localdate(),
        method="check",
        reference="PERSONA-EXTRA",
        actor=SYSTEM,
    )


def _statement_lots():
    from comms import paper_statements
    from core.scoping import system_access

    with system_access("persona statements"):
        period = paper_statements.current()
        return {g["lot"].pk for g in paper_statements.recipients(period)}


@pytest.mark.scenario("statements.monthly_paper")
@pytest.mark.parametrize("who", ["paper_no_login", "sole_no_login", "paper_owner"])
def test_monthly_paper_statements_go_to_paper_homes_with_a_balance_owed(world, who):
    """Statements by post go to owners who owe and get no statement email: the
    owners without a login, and (D183, 0.86.0: one delivery choice) an owner
    with a login who chose mail, once paper statements are on."""
    _set_rule("statements.paper_frequency", "monthly")
    _owe(world, "paper_no_login")
    _credit(world, "sole_no_login")  # demo_join in credit
    _owe(world, "paper_owner")  # owes and chose mail: paper, no statement email
    lots = _statement_lots()
    owes = who in ("paper_no_login", "paper_owner")
    assert (world[who].lot.pk in lots) is owes, f"{who}: {lots}"
    assert world.lots["arrears_owner"].pk not in lots  # email homes never


@pytest.mark.scenario("statements.monthly_paper", persona="sole_no_login")
def test_every_paper_home_by_option(world):
    _set_rule("statements.paper_frequency", "monthly")
    assert _statement_lots() == set()  # nobody owes on paper yet
    _set_rule("statements.paper_every_home", "true")
    lots = _statement_lots()
    assert {world.lots["paper_no_login"].pk, world.lots["demo_join"].pk} <= lots
    assert world.lots["sole_owner"].pk not in lots


@pytest.mark.scenario("statements.monthly_paper", persona="paper_no_login")
def test_the_monthly_run_is_routine_and_the_print_service_waits_for_the_board(world, effects):
    from comms import owner_comms, paper_statements, print_mail
    from comms import services as comms
    from comms.models import Mailing, OwnerCommunication
    from core.scoping import system_access

    _set_rule("statements.paper_frequency", "monthly")
    _owe(world, "paper_no_login")
    today = timezone.localdate()
    with mock.patch.object(paper_statements, "ready", return_value=True):
        first = comms.mail_paper_statements(year=today.year, month=today.month)
        again = comms.mail_paper_statements(year=today.year, month=today.month)
    assert first is not None and again == first, "a rerun makes nothing new"
    with system_access("persona statements"):
        comm = OwnerCommunication.objects.get(pk=first)
        batch = Mailing.objects.get(kind="statement", statement_period=f"{today:%Y-%m}")
    assert comm.approval_required is False
    assert owner_comms.status(comm).state == owner_comms.SENT
    assert {g["lot"] for g in batch.groups} == {world.lots["paper_no_login"].pk}
    assert effects.letters_for("paper_no_login")
    assert print_mail.provider_mailing(batch) is None, "nothing sent to the service unasked"


# --- Announcements also mailed -----------------------------------------------------------------


def _mailed_announcement(world, as_, background_worker, approver="secretary"):
    from comms.models import Announcement, OwnerCommunication
    from core.scoping import system_access

    response = as_("manager").post(
        reverse("announcements"),
        {
            "title": "Pool opens Saturday (persona)",
            "body": "The pool opens on Saturday.\n\nBring your pool tag.",
            "audience": "members",
            "also_mail": "on",
        },
    )
    assert response.status_code == 302
    with system_access("persona announcement"):
        comm = OwnerCommunication.objects.filter(kind="announcement").latest("id")
    assert not Announcement.objects.filter(communication=comm).exists(), "nothing before approval"
    _approve(world, comm, approver, background_worker)
    return comm, Announcement.objects.get(communication=comm)


@pytest.mark.scenario("announcement.mailed")
@pytest.mark.parametrize("who", ["sole_owner", "joint_a", "two_lots", "phone_only"])
def test_the_email_carries_the_full_text_and_a_link_never_an_attachment(
    world, as_, effects, background_worker, who
):
    _comm, announcement = _mailed_announcement(world, as_, background_worker)
    got = [m for m in effects.emailed(who) if "Pool opens Saturday" in m.subject]
    assert got, who
    assert "Bring your pool tag." in got[-1].body
    assert reverse("announcement_detail", args=[announcement.pk]) in got[-1].body
    assert not got[-1].attachments
    assert not effects.letters_for(who)


@pytest.mark.scenario("announcement.mailed")
@pytest.mark.parametrize("who", ["paper_owner", "paper_no_login", "sole_no_login"])
def test_paper_homes_get_the_announcement_as_a_letter(world, as_, effects, background_worker, who):
    comm, _a = _mailed_announcement(world, as_, background_worker)
    letters = effects.letters_for(who)
    assert len(letters) == 1 and letters[0].body == comm.body, who
    assert not [m for m in effects.emailed(who) if "Pool opens Saturday" in m.subject]


@pytest.mark.scenario("announcement.mailed")
@pytest.mark.parametrize("who", ["paper_owner", "paper_no_login"])
def test_the_letter_can_be_previewed_before_submitting(world, as_, effects, who):
    """Owner 2026-12-22: the letters open as a PDF first; nothing is made or sent."""
    import io

    from pypdf import PdfReader

    from comms.models import Announcement, OwnerCommunication
    from core.scoping import system_access

    form = {
        "title": "Pool preview (persona)",
        "body": "The pool opens on Saturday.",
        "audience": "members",
        "also_mail": "on",
        "step": "preview_pdf",
    }
    response = as_("manager").post(reverse("announcements"), form)
    assert response["Content-Type"] == "application/pdf"
    text = " ".join(p.extract_text() for p in PdfReader(io.BytesIO(response.content)).pages)
    assert world[who].person.display_name in " ".join(text.split())
    with system_access("persona preview"):
        assert not OwnerCommunication.objects.filter(subject=form["title"]).exists()
    assert not Announcement.objects.filter(title=form["title"]).exists()
    assert not effects.letters_for(who)
    # An owner can't make one.
    assert as_("paper_owner").post(reverse("announcements"), form).status_code in (403, 404)


@pytest.mark.scenario("announcement.mailed")
@pytest.mark.parametrize("who", ["paper_owner", "sole_owner"])
def test_the_portal_offers_the_mailed_announcement_as_a_pdf(world, as_, background_worker, who):
    from comms import services as comms

    _comm, announcement = _mailed_announcement(world, as_, background_worker)
    client = as_(who)
    page = client.get(reverse("announcement_detail", args=[announcement.pk])).content
    assert b'data-testid="announcement-pdf"' in page
    pdf = client.get(reverse("announcement_pdf", args=[announcement.pk]))
    assert pdf.status_code == 200 and pdf["Content-Type"] == "application/pdf"
    plain = comms.publish_announcement(
        title="Trash day (persona)", body="Trash moves to Tuesday.", actor=world.user("director")
    )
    assert client.get(reverse("announcement_pdf", args=[plain.pk])).status_code == 404


@pytest.mark.scenario("comms.approval")
@pytest.mark.parametrize("who", P.BOARD)
def test_a_board_member_sends_their_own_announcement_after_seeing_the_letters(
    world, as_, effects, background_worker, who
):
    """D-SIMPLER (owner 2026-12-25): the writer sends it; the page counts the letters first."""
    from comms.models import OwnerCommunication
    from core.scoping import system_access

    client = as_(who)
    form = {
        "title": "Trail closed (persona)",
        "body": "The trail is closed on Monday.",
        "audience": "members",
        "also_mail": "on",
    }
    page = client.post(reverse("announcements"), form, follow=True).content
    assert b'data-testid="announcement-cost"' in page and b"Send it" in page
    assert not effects.mailings
    with system_access("persona announcement"):
        comm = OwnerCommunication.objects.get(subject=form["title"])
    with background_worker():
        client.post(reverse("owner_communication_approve", args=[comm.pk]))
    approved = effects.audit("owner_comm.approved")
    assert approved and approved[-1].actor_id == world.user(who).pk
    assert effects.letters_for("paper_no_login")


# --- One owner by email is enough (D174) -------------------------------------------------------


@pytest.mark.scenario("notice.one_owner_rule", persona="sole_no_login")
def test_off_by_default_the_paper_co_owner_still_gets_a_letter(world, effects, background_worker):
    """demo_join: the director takes email, the co-owner without a login gets paper."""
    _sa, comm = _drafted(world, by="manager")
    _approve(world, comm, "treasurer", background_worker)
    assert effects.letters_for("sole_no_login")
    assert effects.emailed("director")


@pytest.mark.scenario("notice.one_owner_rule", persona="sole_no_login")
def test_with_the_rule_on_one_owner_by_email_covers_the_home(world, effects, background_worker):
    from comms import owner_comms

    _set_rule(owner_comms.ONE_OWNER_RULE, "true")
    assert owner_comms.one_owner_rule()[0] is True
    _sa, comm = _drafted(world, by="manager")
    _approve(world, comm, "treasurer", background_worker)
    assert effects.emailed("director")
    assert not effects.letters_for("sole_no_login"), "the emailed co-owner covers the home"
    # A home where nobody takes email still gets its letter.
    assert effects.letters_for("paper_owner") and effects.letters_for("paper_no_login")
    # A bounce of that one email still sends the home a letter.
    effects.mark()
    made = owner_comms.on_bounce(world["director"].person.pk, f"owner_comm:{comm.pk}")
    assert made, "the bounce queued no letter"
    lots = {g["lot"] for m in effects.mailings for g in m.groups}
    assert world.lots["demo_join"].pk in lots


@pytest.mark.scenario("notice.one_owner_rule", persona="president")
def test_the_rule_is_off_until_the_board_records_it(world):
    from comms import owner_comms

    assert owner_comms.one_owner_rule()[0] is False


# --- The pre-launch message hold (D173) -------------------------------------------------------------


@pytest.fixture
def production(world, as_, settings):
    """The production stage of the live portal, where the hold applies. The
    personas sign in first (their clients are made before the switch)."""
    for key in (*P.BOARD, "manager", "auditor", "sysadmin", "sole_owner", "tenant"):
        as_(key)
    settings.DEPLOYMENT_STAGE = "production"
    settings.ENVIRONMENT = "production"
    settings.SEED_DEMO_ALLOWED = False
    settings.EMAIL_REDIRECT_ALL_TO = ""
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    from comms import mailhold
    from core import request_cache

    request_cache.forget("mailhold.")
    assert mailhold.active(), "the hold is on for a fresh install"
    return settings


def _send(*to):
    from django.core.mail import EmailMessage

    from core import email as core_email

    with core_email.mail_kind("notice"), core_email.mail_about("arc_decision", 7):
        EmailMessage("Persona notice", "Body", None, list(to)).send()


def _held():
    from comms.models import HeldMessage

    return HeldMessage.objects.count()


@pytest.mark.scenario("mail.prelaunch_hold")
@pytest.mark.parametrize(
    "who", [*P.BOARD, "sysadmin", "manager", "auditor", "sole_owner", "paper_owner", "tenant"]
)
def test_only_the_board_and_sysadmins_receive_mail_while_held(world, effects, production, who):
    before = _held()
    _send(world[who].email)
    gets = who in (*P.BOARD, "sysadmin")
    assert bool(effects.emailed(who)) is gets, who
    assert _held() == before + (0 if gets else 1)


@pytest.mark.scenario("mail.prelaunch_hold", persona="president")
def test_an_approved_notice_reaches_board_owners_and_holds_everyone_else(
    world, effects, production, background_worker
):
    _sa, comm = _drafted(world, by="manager")
    _approve(world, comm, "treasurer", background_worker)
    assert effects.emailed("president") or effects.emailed("director")
    for key in ("sole_owner", "joint_a", "arc_reviewer"):
        assert not effects.emailed(key), f"{key} got mail during the hold"
    assert _held() >= 3


@pytest.mark.scenario("mail.prelaunch_hold", persona="sole_owner")
def test_a_testers_row_lets_nothing_through(world, effects, production):
    from comms.models import Tester

    Tester.objects.create(email=world["sole_owner"].email, label="Persona")
    _send(world["sole_owner"].email)
    assert not effects.emailed("sole_owner")


@pytest.mark.scenario("mail.prelaunch_hold")
@pytest.mark.parametrize("who", ["president", "sysadmin", "manager", "auditor", "sole_owner"])
def test_the_banner_shows_on_the_board_side_only(world, as_, production, who):
    _send(world["sole_owner"].email)
    page = as_(who).get(reverse("home")).content.decode()
    shown = who in ("president", "sysadmin", "manager", "auditor")
    assert ('data-testid="mail-hold-banner"' in page) is shown, who


@pytest.mark.scenario("mail.prelaunch_hold")
@pytest.mark.parametrize("who", ["sysadmin", "manager", "auditor", "sole_owner", "tenant"])
def test_only_a_board_member_opens_mail_to_the_community(world, as_, effects, production, who):
    from comms.models import MailHold

    client = as_(who)
    assert client.post(reverse("mail_hold_open")).status_code == 403, who
    assert MailHold.get().on is True
    assert not effects.audit("comms.mail_hold_changed")


def _open_mail(as_, who, choice="none", selected=(), effects=None):
    """Open mail on the pages as a board member (D178): review, choice, confirm.
    The worker's release run is run as the worker would, once the decision
    commits (``effects.flush``)."""
    from comms import mailhold_release
    from core import request_cache
    from regression.scenarios import variants

    with mock.patch.object(mailhold_release, "_queue", side_effect=mailhold_release.run):
        variants.open_mail(as_(who), choice=choice, selected=selected)
        if effects is not None:
            effects.flush()
    request_cache.forget("mailhold.")


@pytest.mark.scenario("mail.prelaunch_hold")
@pytest.mark.parametrize("who", ["president", "director"])
def test_a_board_member_opens_mail_and_send_none_discards_what_waited(
    world, as_, effects, production, who
):
    """D178: opening mail is a review; Send none discards what waited (never sent
    later), and from then on owners get mail."""
    from comms import mailhold
    from comms.models import HeldOutcome, HeldPayload, MailHold

    _send(world["sole_owner"].email)
    assert not effects.emailed("sole_owner")
    assert HeldPayload.objects.unscoped("test").count() == 1, (
        "the held message is kept for the review"
    )
    _open_mail(as_, who, "none", effects=effects)
    assert MailHold.get().on is False and not mailhold.active()
    changed = effects.audit("comms.mail_hold_changed")
    assert changed and changed[-1].metadata["on"] is False and changed[-1].metadata["held"] >= 1
    decided = effects.audit("comms.held_mail_decided")
    assert decided and decided[-1].actor_id == world.user(who).pk
    assert decided[-1].metadata == {"choice": "none", "chosen": 0, "discarded": 1}
    assert not effects.emailed("sole_owner"), "Send none: the held message is never sent"
    assert HeldOutcome.objects.filter(outcome="discarded").count() == 1
    assert not HeldPayload.objects.unscoped("test").exists(), "the kept copy is cleared"
    _send(world["sole_owner"].email)
    assert effects.emailed("sole_owner"), "after opening, owners get mail"


@pytest.mark.scenario("mail.prelaunch_hold", persona="president")
def test_a_board_member_sends_the_held_mail_after_review(world, as_, effects, production):
    """D178: Send all releases what waited, each after its recipient is checked
    again, through the normal channel; audited by count."""
    from comms.models import HeldMessage, HeldOutcome, MailHold

    _send(world["sole_owner"].email)
    assert not effects.emailed("sole_owner")
    _open_mail(as_, "president", "all", effects=effects)
    assert MailHold.get().on is False
    assert effects.emailed("sole_owner"), "the reviewed message was sent"
    held = HeldMessage.objects.get()
    assert HeldOutcome.objects.get(held=held).outcome == "released"
    released = effects.audit("comms.held_mail_released")
    assert released and "sole_owner" not in str(released[-1].metadata)


@pytest.mark.scenario("mail.prelaunch_hold", persona="sole_owner")
def test_sign_in_mail_is_counted_but_never_kept_or_sent_later(world, as_, effects, production):
    """D178: sign-in mail (codes, links, invitations) expires: never kept, never
    released, even under Send all."""
    from django.core.mail import EmailMessage

    from comms.models import HeldMessage, HeldPayload
    from core import email as core_email

    with core_email.signin_mail():
        EmailMessage("Your sign-in link", "Body", None, [world["sole_owner"].email]).send()
    assert HeldMessage.objects.count() == 1
    payload = HeldPayload.objects.unscoped("test").get()
    assert not payload.kept and payload.reason == "signin"
    _open_mail(as_, "president", "none", effects=effects)
    assert not effects.emailed("sole_owner")


@pytest.mark.scenario("mail.prelaunch_hold", persona="president")
def test_a_message_held_over_sixty_days_is_discarded_and_never_sent(
    world, as_, effects, production
):
    """Review 0.85.0 L3 (owner 2026-12-08): a hold left on keeps no message
    longer than 60 days. The maintenance job discards it (an append-only
    outcome "expired", its kept copy cleared, audited by count); the
    president's review shows the oldest age and the limit; opening mail
    with Send all sends only the younger one."""
    from django.utils import timezone

    from comms import mailhold_release
    from comms.models import HeldMessage, HeldOutcome, HeldPayload, MailHold
    from comms.tasks import resume_held_mail

    _send(world["sole_owner"].email)
    _send(world["sole_owner"].email)
    old, young = HeldMessage.objects.order_by("id")
    now = timezone.now()
    MailHold.objects.filter(pk=1).update(since=now - timezone.timedelta(days=70))
    HeldMessage.objects.filter(pk=old.pk).update(held_at=now - timezone.timedelta(days=61))
    HeldMessage.objects.filter(pk=young.pk).update(held_at=now - timezone.timedelta(days=10))
    page = as_("president").get(reverse("mail_hold_open")).content.decode()
    assert "held 61 days ago" in page and "over 60 days old are discarded automatically" in page
    effects.mark()
    assert resume_held_mail(timestamp=0) == 1
    assert HeldOutcome.objects.get(held=old).outcome == "expired"
    assert not HeldPayload.objects.unscoped("test").filter(held=old).exists(), (
        "the kept copy is cleared"
    )
    assert HeldPayload.objects.unscoped("test").filter(held=young).exists(), (
        "the younger one is kept"
    )
    expired = effects.audit("comms.held_mail_expired")
    assert expired and expired[-1].metadata == {"expired": 1, "days": 60}
    assert world["sole_owner"].email not in str(expired[-1].metadata)
    assert mailhold_release.review()["oldest_days"] == 10
    _open_mail(as_, "president", "all", effects=effects)
    assert len(effects.emailed("sole_owner")) == 1, "only the younger message is sent"
    assert HeldOutcome.objects.get(held=young).outcome == "released"


@pytest.mark.scenario("mail.prelaunch_hold")
@pytest.mark.parametrize("who", ["sysadmin", "secretary", "manager", "sole_owner"])
def test_a_board_member_or_the_sysadmin_switches_the_hold_back_on(
    world, as_, effects, production, who
):
    from comms import mailhold
    from comms.models import MailHold

    _open_mail(as_, "president")
    client = as_(who)
    effects.mark()
    response = client.post(reverse("mail_hold"))
    if who in ("sysadmin", "secretary"):
        assert response.status_code == 302
        assert MailHold.get().on is True, f"{who} did not switch the hold back on"
    else:
        assert response.status_code == 403
        # The service itself, not only the page (which also needs mail_hold.view).
        with pytest.raises(PermissionDenied):
            mailhold.switch_on(actor=world.user(who))
        assert MailHold.get().on is False, f"{who} switched the hold on"
        assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("mail.prelaunch_hold", persona="phone_only")
def test_a_text_sign_in_code_for_an_owner_is_held(world, production):
    from accounts import twilio_verify

    verify = twilio_verify.TwilioVerify.__new__(twilio_verify.TwilioVerify)
    verify.available = True
    with (
        mock.patch.object(twilio_verify.TwilioVerify, "_request", return_value=(201, {})) as req,
        mock.patch.object(twilio_verify.TwilioVerify, "_service_url", return_value="u"),
        twilio_verify.for_user(world.user("phone_only")),
        pytest.raises(twilio_verify.VerifyError) as refused,
    ):
        verify.start(P.PHONE_NUMBER, "sms")
    assert refused.value.code == "held" and not req.called


@pytest.mark.scenario("comms.approval")
@pytest.mark.parametrize("who", ["auditor", "sysadmin", "sole_owner", "tenant"])
def test_nobody_off_the_board_and_the_manager_drafts_a_notice(world, effects, who):
    """Drafting (owner_comms.draft) is the manager's and the board's only."""
    from django.core.exceptions import PermissionDenied

    from comms import owner_comms
    from comms.models import OwnerCommunication
    from core.scoping import system_access
    from ledger import special_assessments

    sa = _levy(world)
    effects.mark()
    with pytest.raises(
        (
            PermissionDenied,
            owner_comms.CommunicationError,
            special_assessments.SpecialAssessmentError,
        )
    ):
        special_assessments.draft_notice(sa, actor=world.user(who))
    with system_access("persona communications"):
        assert not OwnerCommunication.objects.filter(source_id=sa.pk).exists()
    assert effects.nothing_changed(), effects.changes()
