"""Persona walks for 0.87.0 (B087): the four 0.84.0/0.85.0 features that
waited in ``baseline_b083`` (Import home neighbors, Make this the production
site with the held-mail review, the sole board member, the welcome-letter
invitation), sign-in codes by phone by role (D164 addendum, 0.86.0) and the
color schemes (D182: everyone's own choice; the site default sysadmin only).

Every scenario runs in the shared persona world's savepoint (no committed
test) and asserts what changed, and that a refusal changed nothing. All data
is fictional."""

from __future__ import annotations

import html
import json
from types import SimpleNamespace

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P
from regression.scenarios import variants

pytestmark = pytest.mark.django_db


def _session_request(client, user):
    """The persona's own signed-in session as a service request (the page
    only wraps the service): its second factor is as fresh as its sign-in."""
    return SimpleNamespace(user=user, session=client.session, method="POST", META={}, path="/")


def _stale_request(user):
    return SimpleNamespace(user=user, session={}, method="POST", META={}, path="/")


# =============================================================================================
# arc.neighbor_import: Import home neighbors (D176), board only
# =============================================================================================

HEADER = "lot,left_neighbor,right_neighbor,also_affected"


@pytest.fixture
def clean_scan(monkeypatch):
    from arc import neighbor_import as ni
    from documents.models import ScanResult

    monkeypatch.setattr(ni, "scan", lambda f: (ScanResult.CLEAN, "persona scan"))


def _neighbor_csv(world) -> tuple[bytes, dict]:
    a, b, c, d = (world.lots[k] for k in ("joint", "mixed", "paper_owner", "credit_owner"))
    text = "\n".join(
        [HEADER, f"{a.number},,{b.number},", f"{b.number},{a.number},{c.number},{d.number}"]
    )
    return (text + "\n").encode(), {"a": a, "b": b, "c": c, "d": d}


def _sides(lot) -> dict:
    from arc import signoffs

    sides = signoffs.neighbor_sides(lot)
    return {
        "left": sides["left"].number if sides["left"] else None,
        "right": sides["right"].number if sides["right"] else None,
        "other": sorted(o.number for o in sides["other"]),
    }


def _latest_import():
    from arc.models import NeighborImport
    from core.scoping import system_access

    with system_access("persona: neighbor import"):
        return NeighborImport.objects.order_by("-id").first()


@pytest.mark.scenario("arc.neighbor_import")
@pytest.mark.parametrize("who", P.BOARD)
def test_a_board_member_uploads_checks_and_imports_the_neighbors(
    world, as_, effects, clean_scan, who
):
    content, lots = _neighbor_csv(world)
    assert _sides(lots["a"]) == {"left": None, "right": None, "other": []}
    client = as_(who)
    upload = SimpleUploadedFile("neighbors.csv", content, content_type="text/csv")
    response = client.post(reverse("arc_neighbor_import"), {"file": upload})
    assert response.status_code == 302
    record = _latest_import()
    assert record is not None and record.has_file and record.imported_at is None
    # The check page: the headline counts and nothing written yet.
    page = client.get(reverse("arc_neighbor_import_detail", args=[record.pk]))
    assert page.status_code == 200
    counts = page.context["counts"]
    assert counts["homes_set"] == 2 and counts["neighbors_added"] == 1 + 3
    assert counts["conflicts"] == 0
    assert "Homes to set" in page.content.decode()
    assert _sides(lots["a"])["right"] is None
    response = client.post(
        reverse("arc_neighbor_import_run", args=[record.pk]),
        {"expect": page.context["fingerprint"]},
    )
    assert response.status_code == 302
    assert _sides(lots["a"]) == {"left": None, "right": lots["b"].number, "other": []}
    assert _sides(lots["b"]) == {
        "left": lots["a"].number,
        "right": lots["c"].number,
        "other": [lots["d"].number],
    }
    (event,) = effects.audit("arc.neighbors_imported")
    assert event.actor_id == world.user(who).pk
    assert event.metadata["homes_set"] == 2 and event.metadata["neighbors_added"] == 4
    assert "Persona Lane" not in json.dumps(event.metadata)
    assert len(effects.audit("arc.neighbors_set")) == 2
    assert effects.emails == [] and effects.mailings == []
    # The current list downloads in the same four columns, audited.
    export = client.get(reverse("arc_neighbor_export", args=["csv"]))
    assert export.content.decode("utf-8-sig").splitlines()[0] == HEADER
    assert effects.audit("arc.neighbors_exported")


@pytest.mark.scenario("arc.neighbor_import")
@pytest.mark.parametrize(
    "who",
    ["manager", "sysadmin", "auditor", "arc_reviewer", "committee_chair", "sole_owner", "tenant"],
)
def test_nobody_off_the_board_imports_exports_or_reads_the_file(
    world, as_, effects, clean_scan, who
):
    from arc import neighbor_import as ni

    content, lots = _neighbor_csv(world)
    record = ni.upload(
        SimpleUploadedFile("n.csv", content, content_type="text/csv"),
        actor=world.user("president"),
    )
    effects.mark()
    client = as_(who)
    upload = SimpleUploadedFile("mine.csv", content, content_type="text/csv")
    assert client.post(reverse("arc_neighbor_import"), {"file": upload}).status_code == 403
    for name, args in (
        ("arc_neighbor_import_detail", [record.pk]),
        ("arc_neighbor_import_file", [record.pk]),
        ("arc_neighbor_export", ["csv"]),
        ("arc_neighbor_template", ["xlsx"]),
    ):
        assert client.get(reverse(name, args=args)).status_code == 403, name
    for name in ("arc_neighbor_import_run", "arc_neighbor_import_remove"):
        response = client.post(reverse(name, args=[record.pk]), {"expect": "x"})
        assert response.status_code == 403, name
    record.refresh_from_db()
    assert record.has_file and record.imported_at is None
    assert _latest_import().pk == record.pk
    assert _sides(lots["a"]) == {"left": None, "right": None, "other": []}
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("arc.neighbor_import", persona="anonymous")
def test_a_visitor_is_sent_to_sign_in(world, as_, effects, clean_scan):
    from arc import neighbor_import as ni

    content, lots = _neighbor_csv(world)
    record = ni.upload(
        SimpleUploadedFile("n.csv", content, content_type="text/csv"),
        actor=world.user("president"),
    )
    effects.mark()
    client = as_("anonymous")
    for url in (
        reverse("arc_neighbor_import"),
        reverse("arc_neighbor_import_detail", args=[record.pk]),
        reverse("arc_neighbor_import_file", args=[record.pk]),
    ):
        response = client.get(url)
        assert response.status_code == 302 and response["Location"].startswith(
            reverse("account_login")
        )
    response = client.post(reverse("arc_neighbor_import_run", args=[record.pk]), {"expect": "x"})
    assert response.status_code == 302
    record.refresh_from_db()
    assert record.imported_at is None and _sides(lots["b"])["left"] is None
    assert effects.nothing_changed(), effects.changes()


# =============================================================================================
# server.make_production: Server tasks -> Make this the production site (D178), sysadmin only
# =============================================================================================


@pytest.fixture
def poc(settings, world):
    from comms.models import MailHold
    from core.models import UpdateStatus
    from core.scoping import system_access

    settings.DEPLOYMENT_STAGE = "poc"
    settings.ENVIRONMENT = "production"
    with system_access("persona: a POC install"):
        UpdateStatus.objects.update_or_create(pk=1, defaults={"agent_seen_at": timezone.now()})
        MailHold.objects.update_or_create(pk=1, defaults={"on": False})
    return settings


def _hold_on() -> bool:
    from comms.models import MailHold
    from core.scoping import system_access

    with system_access("persona: the hold"):
        return MailHold.objects.get(pk=1).on


def _production_tasks():
    from core.models import HostTask
    from core.scoping import system_access

    with system_access("persona: server tasks"):
        return list(HostTask.objects.filter(kind=HostTask.Kind.MAKE_PRODUCTION))


@pytest.mark.scenario("server.make_production", persona="sysadmin")
def test_the_sysadmin_switches_to_production_with_the_hold_on_and_the_board_told(
    world, as_, effects, poc
):
    from core import make_production

    client = as_("sysadmin")
    assert make_production.offered()
    page = client.get(reverse("make_production"))
    assert page.status_code == 200  # the sign-in's check is fresh
    text = page.content.decode()
    assert "Type PRODUCTION to confirm" in text
    for words in (".sh", "sudo", "manage.py", "infra/poc"):
        assert words not in text
    effects.mark()
    response = client.post(reverse("make_production"), {"confirm": "PRODUCTION"})
    (task,) = _production_tasks()
    assert response["Location"] == reverse("host_task_detail", args=[task.pk])
    assert task.requested_by_id == world.user("sysadmin").pk
    assert _hold_on() is True
    (event,) = effects.audit("system.production_requested")
    assert event.actor_id == world.user("sysadmin").pk
    assert event.metadata["mail_hold_switched_on"] is True
    assert "DEPLOYMENT_STAGE" in event.metadata["settings"]
    for key in P.BOARD:
        (_mail,) = [m for m in effects.emailed(key) if "production site" in m.subject]
    assert not effects.emailed("sole_owner") and not effects.emailed("manager")


@pytest.mark.scenario("server.make_production", persona="sysadmin")
def test_the_wrong_word_or_demo_data_starts_nothing(world, as_, effects, poc):
    from community import services
    from core.policy import SYSTEM

    client = as_("sysadmin")
    effects.mark()
    response = client.post(reverse("make_production"), {"confirm": "production"})
    assert response.status_code == 302 and response["Location"] == reverse("make_production")
    assert _production_tasks() == [] and _hold_on() is False
    services.record_person(display_name="Avery Applewood (demo)", actor=SYSTEM)
    effects.mark()
    page = client.get(reverse("make_production")).content.decode()
    assert "demo data" in page
    client.post(reverse("make_production"), {"confirm": "PRODUCTION"})
    assert _production_tasks() == [] and _hold_on() is False
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("server.make_production")
@pytest.mark.parametrize("who", ["president", "treasurer", "manager", "auditor", "sole_owner"])
def test_nobody_but_a_sysadmin_asks_for_the_switch(world, as_, effects, poc, who):
    client = as_(who)
    effects.mark()
    assert client.get(reverse("make_production")).status_code == 403
    assert client.post(reverse("make_production"), {"confirm": "PRODUCTION"}).status_code == 403
    assert _production_tasks() == [] and _hold_on() is False
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("server.make_production", persona="anonymous")
def test_a_visitor_never_reaches_the_switch(world, as_, effects, poc):
    response = as_("anonymous").post(reverse("make_production"), {"confirm": "PRODUCTION"})
    assert response.status_code == 302 and "login" in response["Location"]
    assert _production_tasks() == [] and effects.nothing_changed()


@pytest.mark.scenario("server.make_production", persona="sysadmin")
def test_on_the_test_box_or_once_live_the_page_is_gone(world, as_, effects, poc):
    client = as_("sysadmin")
    for stage, environment in (("production", "production"), ("poc", "test")):
        poc.DEPLOYMENT_STAGE, poc.ENVIRONMENT = stage, environment
        assert client.get(reverse("make_production")).status_code == 404
        assert client.post(reverse("make_production"), {"confirm": "PRODUCTION"}).status_code == 404
    assert _production_tasks() == [] and effects.nothing_changed()


@pytest.mark.scenario("server.make_production", persona="sysadmin")
def test_after_the_switch_testers_go_and_the_board_is_told_how_to_open_mail(
    world, as_, effects, poc
):
    from comms.models import Tester
    from core import host_tasks
    from core.models import HostTask
    from core.scoping import system_access

    with system_access("persona: a finished switch"):
        Tester.objects.create(email="tester@persona.example.com")
        task = HostTask.objects.create(
            kind=HostTask.Kind.MAKE_PRODUCTION,
            requested_by=world.user("sysadmin"),
            requested_by_user_id=world.user("sysadmin").pk,
            state=HostTask.State.SUCCEEDED,
            finished_at=timezone.now(),
            summary="Done: this is the production site.",
        )
    poc.DEPLOYMENT_STAGE = "production"  # the recreated web container
    effects.mark()
    host_tasks.record_finished()
    with system_access("persona: testers"):
        assert not Tester.objects.unscoped("test").exists()
    (event,) = effects.audit("system.production_switched")
    assert event.metadata["testers_removed"] == 1 and event.target_id == str(task.pk)
    told = [m for m in effects.emailed("president") if reverse("mail_hold_open") in m.body]
    assert told, [m.subject for m in effects.emailed("president")]
    page = as_("sysadmin").get(reverse("host_task_detail", args=[task.pk])).content.decode()
    assert 'data-testid="production-next"' in page and reverse("mail_hold_open") in page


# =============================================================================================
# mail_hold.held_review: opening mail shows what the hold kept; a board member chooses (D178)
# =============================================================================================


@pytest.fixture
def held(world, as_, settings, run_tasks):
    """Production with the hold on; two messages held for owners."""
    from django.core.mail import EmailMultiAlternatives

    from comms import mailhold
    from comms.models import HeldMessage
    from core import email as core_email
    from core import request_cache
    from core.scoping import system_access

    for key in (*P.BOARD, "manager", "sysadmin", "auditor", "sole_owner"):
        as_(key)
    settings.DEPLOYMENT_STAGE = "production"
    settings.ENVIRONMENT = "production"
    settings.SEED_DEMO_ALLOWED = False
    settings.EMAIL_REDIRECT_ALL_TO = ""
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    request_cache.forget("mailhold.")
    assert mailhold.active()
    for key, subject in (("sole_owner", "Your ARC decision"), ("joint_a", "Your statement")):
        with core_email.mail_kind("board"), core_email.mail_about("arc_decision", 7):
            EmailMultiAlternatives(subject, "Body", None, [world[key].email]).send()
    with system_access("persona: held mail"):
        rows = list(HeldMessage.objects.order_by("-id")[:2])[::-1]
    return {"sole_owner": rows[0], "joint_a": rows[1]}


def _outcomes():
    from comms.models import HeldOutcome
    from core.scoping import system_access

    with system_access("persona: outcomes"):
        return {o.held_id: o.outcome for o in HeldOutcome.objects.all()}


@pytest.mark.scenario("mail_hold.held_review")
@pytest.mark.parametrize("who", P.BOARD)
def test_a_board_member_sends_the_chosen_held_message_and_discards_the_rest(
    world, as_, effects, held, who
):
    from comms import mailhold

    client = as_(who)
    page = client.get(reverse("mail_hold_open")).content.decode()
    assert "Your ARC decision" in page and "Your statement" in page
    effects.mark()
    variants.open_mail(client, "selected", [held["sole_owner"].pk])
    assert mailhold.active() is False
    effects.flush()  # the release runs once the choice commits, as the worker would
    outcomes = _outcomes()
    assert outcomes[held["sole_owner"].pk] == "released"
    assert outcomes[held["joint_a"].pk] == "discarded"
    (_sent,) = [m for m in effects.emailed("sole_owner") if m.subject == "Your ARC decision"]
    assert not [m for m in effects.emailed("joint_a") if m.subject == "Your statement"]
    events = effects.audit()
    texts = json.dumps([e.metadata for e in events], default=str)
    assert "Your ARC decision" not in texts and world["sole_owner"].email not in texts
    assert any(e.actor_id == world.user(who).pk for e in events)


@pytest.mark.scenario("mail_hold.held_review")
@pytest.mark.parametrize("who", ["manager", "sysadmin", "auditor", "sole_owner"])
def test_nobody_off_the_board_opens_mail_or_sees_what_waits(world, as_, effects, held, who):
    from comms import mailhold

    client = as_(who)
    effects.mark()
    page = client.get(reverse("mail_hold_open"))
    assert page.status_code in (403, 404)
    assert "Your ARC decision" not in page.content.decode()
    response = client.post(
        reverse("mail_hold_open"), {"choice": "all", "shown": "", "step": "confirm"}
    )
    assert response.status_code in (403, 404)
    assert mailhold.active() is True and _outcomes() == {}
    assert effects.nothing_changed(), effects.changes()


# =============================================================================================
# board.sole_member: a board of one completes every board step alone (D177)
# =============================================================================================


def _end_seat(world, key, reason, actor_key=None):
    from community import services
    from community.models import BoardSeat
    from core.scoping import system_access

    with system_access("persona: a seat"):
        seat = BoardSeat.objects.active().get(person__user=world.user(key))
    services.end_board_seat(seat, reason=reason, actor=world.user(actor_key or key))


def _sole_rows():
    from core import sole_board
    from core.models import SoloApproval
    from core.scoping import system_access

    with system_access("persona: solo approvals"):
        return list(SoloApproval.objects.filter(basis=sole_board.BASIS))


def _co_owner_on(world, key, request):
    """The page step: record a co-owner on the actor's own home (an own matter)."""
    from community import services
    from core.policy import SYSTEM

    person = services.record_person(display_name="Persona Co-owner (fictional)", actor=SYSTEM)
    return services.record_ownership(
        person=person,
        lot=world[key].lots[0],
        start_date=timezone.localdate(),
        actor=world.user(key),
        request=request,
    )


@pytest.fixture
def sole_president(world):
    for key in ("treasurer", "secretary", "director"):
        _end_seat(world, key, "resigned")
    from core import policy, sole_board

    policy.invalidate_roles()
    assert sole_board.holds() and sole_board.applies(world.user("president"))
    return world.user("president")


@pytest.mark.scenario("board.sole_member", persona="president")
def test_the_sole_member_records_a_co_owner_on_their_own_home_alone_and_it_is_listed(
    world, as_, effects, sole_president
):
    from community.models import Ownership
    from community.services import CommunityError
    from core.scoping import system_access

    client = as_("president")
    page = client.get(reverse("sole_board")).content.decode()
    assert "data-sole-board-banner" in page
    # Without a fresh check: refused, nothing recorded.
    effects.mark()
    with pytest.raises(CommunityError) as refused:
        _co_owner_on(world, "president", _stale_request(sole_president))
    assert "only board member" in str(refused.value)
    assert _sole_rows() == []
    # With the sign-in's fresh check: done alone, recorded and audited.
    _co_owner_on(world, "president", _session_request(client, sole_president))
    with system_access("persona: owners"):
        owners = Ownership.objects.active().filter(lot=world["president"].lots[0]).count()
    assert owners == 2
    (row,) = _sole_rows()
    assert row.action == "account.record_ownership"
    assert row.lot_number == str(world["president"].lots[0].number)
    (event,) = effects.audit("sole_board.approved_alone")
    assert event.actor_id == sole_president.pk
    assert set(event.metadata) == {"action", "area", "target_type", "target_id"}
    assert "account.record_ownership" in client.get(reverse("sole_board")).content.decode()


@pytest.mark.scenario("board.sole_member", persona="president")
def test_with_four_members_the_own_home_step_is_refused_even_fresh(world, as_, effects):
    from community.services import CommunityError

    client = as_("president")
    effects.mark()
    with pytest.raises(CommunityError):
        _co_owner_on(world, "president", _session_request(client, world.user("president")))
    assert _sole_rows() == []
    assert "data-sole-board-banner" not in client.get(reverse("sole_board")).content.decode()
    assert not effects.audit("sole_board.approved_alone")


@pytest.mark.scenario("board.sole_member", persona="president")
def test_removing_the_last_colleague_withholds_the_rule_for_90_days(world, as_, effects):
    from community.services import CommunityError
    from core import policy, sole_board

    for key in ("treasurer", "secretary"):
        _end_seat(world, key, "resigned")
    _end_seat(world, "director", "removed", actor_key="president")
    policy.invalidate_roles()
    assert sole_board.holds() and not sole_board.applies(world.user("president"))
    effects.mark()
    with pytest.raises(CommunityError):
        _co_owner_on(
            world, "president", _session_request(as_("president"), world.user("president"))
        )
    assert _sole_rows() == [] and not effects.audit("sole_board.approved_alone")


@pytest.mark.scenario("board.sole_member", persona="president")
def test_a_board_seat_for_oneself_is_still_refused(world, as_, effects, sole_president):
    from community import services
    from community.models import BoardSeat, SeatType
    from community.services import CommunityError
    from core.scoping import system_access

    with system_access("persona: seats"):
        before = BoardSeat.objects.count()
    effects.mark()
    with pytest.raises(CommunityError):
        services.record_board_seat(
            person=world["president"].person,
            seat_type=SeatType.OWNER_ELECTED,
            term_start=timezone.localdate(),
            actor=sole_president,
            request=_session_request(as_("president"), sole_president),
        )
    with system_access("persona: seats"):
        assert BoardSeat.objects.count() == before
    assert _sole_rows() == []


@pytest.mark.scenario("board.sole_member", persona="treasurer")
def test_the_next_board_member_reads_and_acknowledges_the_done_alone_list(
    world, as_, effects, sole_president
):
    from community import services
    from community.models import SeatType
    from core import my_items, policy, request_cache, sole_board
    from core.models import SoleBoardAcknowledgement
    from core.policy import SYSTEM
    from core.scoping import system_access

    _co_owner_on(world, "president", _session_request(as_("president"), sole_president))
    effects.mark()
    services.record_board_seat(
        person=world["treasurer"].person,
        seat_type=SeatType.OWNER_ELECTED,
        term_start=timezone.localdate(),
        actor=SYSTEM,
    )
    policy.invalidate_roles()
    assert not sole_board.holds()
    assert effects.audit("sole_board.ended")
    treasurer = world.user("treasurer")
    treasurer.refresh_from_db()
    request_cache.forget()
    titles = [i.title for i in my_items.items_for(treasurer)]
    assert "Done alone by the sole board member" in titles
    client = as_("treasurer")
    page = client.get(reverse("sole_board")).content.decode()
    assert "account.record_ownership" in page and "I have read the list" in page
    assert client.post(reverse("sole_board")).status_code == 302
    with system_access("persona: acknowledgements"):
        assert SoleBoardAcknowledgement.objects.filter(by=treasurer).exists()
    (event,) = effects.audit("sole_board.acknowledged")
    assert event.actor_id == treasurer.pk
    assert sole_board.unacknowledged(treasurer) == []
    # The sole member's own steps are never theirs to acknowledge.
    assert sole_board.unacknowledged(sole_president) == []


@pytest.mark.scenario("board.sole_member")
@pytest.mark.parametrize("who", ["manager", "sysadmin", "auditor", "sole_owner"])
def test_nobody_off_the_board_gains_the_rule_or_sees_the_list(
    world, as_, effects, sole_president, who
):
    from core import sole_board
    from core.models import SoleBoardAcknowledgement
    from core.scoping import system_access

    user = world.user(who)
    client = as_(who)
    assert not sole_board.applies(user)
    assert not sole_board.may_act_alone(user, _session_request(client, user))
    effects.mark()
    assert client.get(reverse("sole_board")).status_code in (403, 404)
    assert client.post(reverse("sole_board")).status_code in (403, 404)
    with system_access("persona: acknowledgements"):
        assert not SoleBoardAcknowledgement.objects.filter(by=user).exists()
    assert "data-sole-board-banner" not in client.get(reverse("home"), follow=True).content.decode()
    assert effects.nothing_changed(), effects.changes()


# =============================================================================================
# invite.welcome_letter: the emailed invitation is the welcome letter (B084, D157 amended)
# =============================================================================================

LINK = "/invite/"


@pytest.fixture
def branded(settings):
    """The portal's one backend, which adds the branded HTML part."""
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_REDIRECT_ALL_TO = ""


def _html(message) -> str:
    parts = [c for c, mime in getattr(message, "alternatives", []) if mime == "text/html"]
    assert len(parts) == 1
    return parts[0]


def _invitations(person):
    from accounts.models import Invitation
    from core.scoping import system_access

    with system_access("persona: invitations"):
        return list(Invitation.objects.unscoped("persona").filter(person=person))


def _invite(as_, who, person):
    return as_(who).post(reverse("invite_person", args=[person.pk]))


@pytest.mark.scenario("invite.welcome_letter")
@pytest.mark.parametrize("who", P.BOARD)
def test_an_owner_without_a_login_gets_the_welcome_letter_with_the_button(
    world, as_, effects, branded, run_tasks, who
):
    owner = world["paper_no_login"]
    street = owner.lots[0].street_address
    response = _invite(as_, who, owner.person)
    assert response.status_code == 302
    assert len(_invitations(owner.person)) == 1
    (message,) = effects.emailed("paper_no_login")
    # An owner of two years is told the portal is here, not welcomed to the neighborhood
    # (D-LAUNCH-LETTER).
    assert message.subject.startswith("Activate your ")
    text = message.body
    assert f"your account for {street} is ready" in text
    assert "Welcome to the neighborhood" not in text
    assert "$" in text and "You can now activate your Homeowner Account" in text
    assert text.count(LINK) == 1
    # 0.88.0: the why-line after the button (no "Not sure this email is real?").
    assert text.index(LINK) < text.index("You were sent this email because")
    assert "Not sure this email is real?" not in text
    assert ">Activate your Account</a>" in _html(message)
    # One owner's invitation never names another home; the audit never the token.
    assert world["sole_owner"].lots[0].street_address not in text
    token = text.split(LINK, 1)[1].split("/", 1)[0]
    audit = json.dumps([[e.action, e.metadata] for e in effects.audit()], default=str)
    assert token not in audit and owner.email not in audit
    assert any(e.actor_id == world.user(who).pk for e in effects.audit())


@pytest.mark.scenario("invite.welcome_letter", persona="household_no_login")
def test_a_household_member_gets_the_household_letter_without_dues(
    world, as_, effects, branded, run_tasks
):
    member = world["household_no_login"]
    _invite(as_, "president", member.person)
    (message,) = effects.emailed("household_no_login")
    text, page = message.body, _html(message)
    assert message.subject == "Welcome to the neighborhood!"
    assert "You can now activate your account on our portal:" in text
    assert "Homeowner Account" not in text
    for part in (text, page):
        assert "$" not in part
        for word in ("assessment", "dues", "autopay"):
            assert word not in part.lower()
    assert text.count(LINK) == 1 and ">Activate your Account</a>" in page


@pytest.mark.scenario("invite.welcome_letter", persona="president")
def test_someone_with_no_home_gets_the_short_invitation(world, as_, effects, branded, run_tasks):
    from community import services

    person = services.record_person(
        display_name="Nadia Nohome (fictional)",
        email="nadia.nohome@persona.example.com",
        actor=world.user("president"),
    )
    _invite(as_, "president", person)
    (message,) = effects.emailed("nadia.nohome@persona.example.com")
    assert message.subject != "Welcome to the neighborhood!"
    assert "Persona Lane" not in message.body and "$" not in message.body
    # 0.88.0: a warm welcome with the why-line, no "ignore it" or "not sure" advice.
    assert "You were sent this email because" in message.body
    assert "Not sure this email is real?" not in message.body
    assert message.body.count(LINK) == 1 and ">Activate your account</a>" in _html(message)


@pytest.mark.scenario("invite.welcome_letter")
@pytest.mark.parametrize("who", ["manager", "sysadmin", "auditor", "sole_owner", "tenant"])
def test_nobody_off_the_board_sends_an_invitation(world, as_, effects, branded, run_tasks, who):
    owner = world["paper_no_login"]
    effects.mark()
    assert _invite(as_, who, owner.person).status_code in (403, 404)
    assert _invitations(owner.person) == []
    assert effects.emailed("paper_no_login") == []
    assert effects.nothing_changed(), effects.changes()


# =============================================================================================
# signin.phone_codes: codes by phone for anyone without an elevated role (D164 addendum)
# =============================================================================================

NUMBER_TYPED = "(215) 555-0142"
NUMBER = "+12155550142"
GOLIVE = "available once owner accounts open"


class _Verify:
    name = "fake"
    available = True

    def __init__(self):
        self.sent: list[tuple[str, str]] = []

    def start(self, to, channel):
        self.sent.append((to, channel))

    def check(self, to, code):
        return code == P.PHONE_CODE

    def lookup(self, number, *, last_verified=None):
        from accounts.twilio_verify import LineCheck

        return LineCheck(True)

    def check_service(self):
        return True


@pytest.fixture
def verify(monkeypatch):
    from accounts import phone_signin

    double = _Verify()
    monkeypatch.setattr(phone_signin, "provider", lambda: double)
    return double


def _phone_rows(user):
    from accounts.models import PhoneSignIn
    from core.scoping import system_access

    with system_access("persona: phone"):
        return list(PhoneSignIn.objects.filter(user=user))


def _enrol(world, as_, who):
    client = as_(who)
    setup = client.get(reverse("mfa_phone_setup"))
    sent = client.post(reverse("mfa_phone_setup"), {"number": NUMBER_TYPED, "channel": "sms"})
    return client, setup, sent


ALLOWED_PHONE = (
    "committee_chair",
    "committee_member",
    "other_committee",
    "sole_owner",
    "joint_a",
    "two_lots",
    "paper_owner",
    "arrears_owner",
    "buyer",
    "former_owner",
    "tenant",
    "authorized",
    "view_only",
)
ELEVATED = (*P.BOARD, "manager", "auditor", "sysadmin", "arc_reviewer")


@pytest.mark.scenario("signin.phone_codes")
@pytest.mark.parametrize("who", ALLOWED_PHONE)
def test_anyone_without_an_elevated_role_sets_up_codes_by_phone(world, as_, effects, verify, who):
    from accounts import phone_signin

    user = world.user(who)
    assert phone_signin.eligible(user) and phone_signin.enrol_refusal(user) == ""
    effects.mark()
    client, setup, sent = _enrol(world, as_, who)
    assert setup.status_code == 200
    assert sent["Location"] == reverse("mfa_phone_confirm")
    assert verify.sent == [(NUMBER, "sms")]
    done = client.post(reverse("mfa_phone_confirm"), {"code": P.PHONE_CODE})
    assert done.status_code == 302
    (row,) = _phone_rows(user)
    assert row.number == NUMBER
    # The login could already sign in: the number works from tomorrow.
    assert row.usable_from > timezone.now()
    audit = json.dumps([[e.action, e.metadata] for e in effects.audit()], default=str)
    assert "0142" not in audit and P.PHONE_CODE not in audit
    assert any(e.actor_id == user.pk for e in effects.audit())


@pytest.mark.scenario("signin.phone_codes")
@pytest.mark.parametrize("who", ELEVATED)
def test_board_and_staff_are_never_offered_codes_by_phone(world, as_, effects, verify, who):
    from accounts import phone_signin

    user = world.user(who)
    assert phone_signin.enrol_refusal(user) == "not_eligible"
    client = as_(who)
    effects.mark()
    assert "phone-signin-option" not in client.get(reverse("mfa_index")).content.decode()
    client, setup, sent = _enrol(world, as_, who)
    assert setup.status_code == 404 and sent.status_code == 404
    assert verify.sent == [] and _phone_rows(user) == []
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("signin.phone_codes", persona="sole_owner")
def test_an_elevated_role_ended_within_30_days_still_refuses_then_allows(
    world, as_, effects, verify
):
    from accounts import phone_signin
    from community import services
    from community.models import AppointedBy, Role, RoleAssignment
    from core import policy
    from core.scoping import system_access

    user = world.user("sole_owner")
    services.grant_role(
        person=world["sole_owner"].person,
        role=Role.ARC_REVIEWER,
        start_date=timezone.localdate() - timezone.timedelta(days=200),
        appointed_by=AppointedBy.BOARD,
        actor=world.user("president"),
    )

    def ended(days):
        with system_access("persona: a role ended"):
            RoleAssignment.objects.filter(person__user=user, role=Role.ARC_REVIEWER).update(
                end_date=timezone.localdate() - timezone.timedelta(days=days)
            )
        policy.invalidate_roles()
        user.refresh_from_db()

    ended(10)
    assert policy.held_roles(user).groups & policy.ELEVATED == frozenset()
    assert phone_signin.enrol_refusal(user) == "not_eligible"
    effects.mark()
    _client, setup, sent = _enrol(world, as_, "sole_owner")
    assert setup.status_code == 404 and sent.status_code == 404
    assert verify.sent == [] and _phone_rows(user) == []
    assert effects.nothing_changed(), effects.changes()
    ended(31)
    assert phone_signin.eligible(user) and phone_signin.enrol_refusal(user) == ""


@pytest.mark.scenario("signin.phone_codes", persona="president")
def test_the_board_sees_why_codes_are_not_offered_and_never_the_number(world, as_, effects, verify):
    """The note is on the page of someone not yet set up (invited, no second factor)."""
    from community import services
    from community.models import AppointedBy, Role
    from core import policy

    client = as_("president")
    invited = world["unenrolled"].person
    page = client.get(reverse("person_detail", args=[invited.pk])).content
    assert b"person-phone-note" not in page  # codes would be offered to them
    effects.mark()
    services.grant_role(
        person=invited,
        role=Role.ARC_REVIEWER,
        start_date=timezone.localdate(),
        appointed_by=AppointedBy.BOARD,
        actor=world.user("president"),
    )
    policy.invalidate_roles()
    page = html.unescape(client.get(reverse("person_detail", args=[invited.pk])).content.decode())
    assert "person-phone-note" in page and "a board seat, an office or a staff role" in page
    page = client.get(reverse("person_detail", args=[world["phone_only"].person.pk])).content
    assert P.PHONE_NUMBER.encode() not in page and b"555-0199" not in page
    assert any(e.actor_id == world.user("president").pk for e in effects.audit())


@pytest.mark.scenario("signin.phone_codes")
@pytest.mark.parametrize("who", ["sole_owner", "tenant", "manager"])
def test_nobody_off_the_board_reads_the_note(world, as_, effects, verify, who):
    client = as_(who)
    effects.mark()
    other = world["committee_member"].person
    assert client.get(reverse("person_detail", args=[other.pk])).status_code in (403, 404)
    assert client.get(reverse("rollout")).status_code in (403, 404)
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("signin.phone_codes", persona="sole_owner")
@variants.cases("signin.phone_codes", group=0)
def test_the_switch_decides_whether_codes_are_offered(world, as_, effects, verify, variant):
    user = world.user("sole_owner")
    _client, setup, sent = _enrol(world, as_, "sole_owner")
    if variant.on("feature:phone_signin"):
        assert setup.status_code == 200 and sent["Location"] == reverse("mfa_phone_confirm")
        assert verify.sent == [(NUMBER, "sms")]
    else:
        assert setup.status_code == 404 and sent.status_code == 404
        assert verify.sent == [] and _phone_rows(user) == []
        assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("signin.phone_codes", persona="sole_owner")
@variants.cases("signin.phone_codes", group=1)
def test_under_the_mail_hold_the_option_reads_available_after_golive(
    world, as_, effects, verify, variant
):
    from accounts import phone_signin

    user = world.user("sole_owner")
    held = variant["mail_hold"] == "held"
    assert (phone_signin.enrol_refusal(user) == "golive") is held
    _client, setup, sent = _enrol(world, as_, "sole_owner")
    if held:
        assert GOLIVE in setup.content.decode() and GOLIVE in sent.content.decode()
        assert verify.sent == [] and _phone_rows(user) == []
        # The board's note on the page of an owner not yet signed up says why.
        note = html.unescape(
            as_("president")
            .get(reverse("person_detail", args=[world["paper_no_login"].person.pk]))
            .content.decode()
        )
        assert "pre-launch message hold is on" in note
    else:
        assert sent["Location"] == reverse("mfa_phone_confirm")
        assert verify.sent == [(NUMBER, "sms")]


# =============================================================================================
# appearance.own_scheme and appearance.site_scheme (D182)
# =============================================================================================


@pytest.fixture
def scheme_cache():
    from core import env_appearance

    env_appearance.clear_cache()
    yield
    env_appearance.clear_cache()


WITH_MFA = tuple(k for k in P.LOGINS if k != "unenrolled")


def _html_tag(response) -> str:
    text = response.content.decode()
    start = text.index("<html")
    return text[start : text.index(">", start) + 1]


@pytest.mark.scenario("appearance.own_scheme")
@pytest.mark.parametrize("who", WITH_MFA)
def test_everyone_picks_their_own_mode_and_scheme_and_never_anothers(
    world, as_, effects, scheme_cache, who
):
    user = world.user(who)
    other = world.user("sole_owner" if who != "sole_owner" else "joint_a")
    client = as_(who)
    effects.mark()
    response = client.post(
        reverse("appearance_save"), {"theme_mode": "dark", "color_scheme": "rose"}
    )
    assert response.status_code == 302
    user.refresh_from_db()
    other.refresh_from_db()
    assert (user.theme_mode, user.color_scheme) == ("dark", "rose")
    assert (other.theme_mode, other.color_scheme) == ("system", "")
    tag = _html_tag(client.get(reverse("my_profile"), follow=True))
    assert 'data-theme="dark"' in tag and 'data-scheme="rose"' in tag
    # A display choice: not audited, nothing sent.
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("appearance.own_scheme", persona="sole_owner")
def test_a_bad_choice_changes_nothing(world, as_, effects, scheme_cache):
    user = world.user("sole_owner")
    client = as_("sole_owner")
    client.post(reverse("appearance_save"), {"theme_mode": "neon", "color_scheme": "rose"})
    client.post(reverse("appearance_save"), {"theme_mode": "light", "color_scheme": "nope"})
    user.refresh_from_db()
    assert (user.theme_mode, user.color_scheme) == ("system", "")


@pytest.mark.scenario("appearance.own_scheme", persona="anonymous")
def test_a_visitor_or_an_unenrolled_login_saves_nothing(world, as_, effects, scheme_cache):
    from accounts.models import User

    for who in ("anonymous", "unenrolled"):
        response = as_(who).post(reverse("appearance_save"), {"theme_mode": "dark"})
        assert response.status_code == 302
        assert not response["Location"].startswith(reverse("my_profile"))
    assert not User.objects.filter(theme_mode="dark").exists()
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("appearance.site_scheme", persona="sysadmin")
def test_the_sysadmin_sets_this_sites_default_audited_by_name(world, as_, effects, scheme_cache):
    from core import env_appearance

    client = as_("sysadmin")
    assert client.get(reverse("site_scheme")).status_code == 200
    effects.mark()
    assert client.post(reverse("site_scheme"), {"color_scheme": "walnut"}).status_code == 302
    assert env_appearance.site_default() == "walnut"
    (event,) = effects.audit("core.site_scheme_changed")
    assert event.actor_id == world.user("sysadmin").pk
    assert event.metadata == {
        "setting": "site_default_scheme",
        "environment": env_appearance.key(),
        "scheme": "walnut",
    }
    # Everyone without their own choice sees it; a person's own choice wins.
    assert 'data-scheme="walnut"' in _html_tag(as_("sole_owner").get(reverse("my_profile")))
    as_("joint_a").post(
        reverse("appearance_save"), {"theme_mode": "system", "color_scheme": "slate"}
    )
    assert 'data-scheme="slate"' in _html_tag(as_("joint_a").get(reverse("my_profile")))
    # Saving the same again writes nothing.
    client.post(reverse("site_scheme"), {"color_scheme": "walnut"})
    assert len(effects.audit("core.site_scheme_changed")) == 1
    assert effects.emails == []


@pytest.mark.scenario("appearance.site_scheme")
@pytest.mark.parametrize(
    "who", [*P.BOARD, "manager", "auditor", "arc_reviewer", "sole_owner", "tenant"]
)
def test_only_a_sysadmin_changes_the_site_default(world, as_, effects, scheme_cache, who):
    from django.core.exceptions import PermissionDenied

    from core import env_appearance

    before = env_appearance.site_default()
    client = as_(who)
    effects.mark()
    assert client.get(reverse("site_scheme")).status_code in (403, 404)
    assert client.post(reverse("site_scheme"), {"color_scheme": "rose"}).status_code in (403, 404)
    with pytest.raises(PermissionDenied):
        env_appearance.save(scheme="rose", actor=world.user(who))
    env_appearance.clear_cache()
    assert env_appearance.site_default() == before
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("appearance.site_scheme", persona="anonymous")
def test_a_visitor_never_reaches_the_site_default(world, as_, effects, scheme_cache):
    from core import env_appearance

    before = env_appearance.site_default()
    response = as_("anonymous").post(reverse("site_scheme"), {"color_scheme": "rose"})
    assert response.status_code == 302 and "login" in response["Location"]
    env_appearance.clear_cache()
    assert env_appearance.site_default() == before and effects.nothing_changed()
