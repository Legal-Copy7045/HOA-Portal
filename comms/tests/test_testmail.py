"""Test-system mail goes only to testers (D163, owner 2026-12-01).

Every email of a test system goes to exactly one address: the tester who
clicked, else the tester who created the item, else a tester it was addressed
to, else the fallback inbox, else nowhere; never anyone else (Cc, Bcc,
Reply-To, recipient headers and mass mailings included). Push and texts
likewise. Production settings never load any of it. The Testers page: test
systems only, sysadmins with a fresh second factor, audited by count."""

from __future__ import annotations

import datetime
import importlib
import inspect
import sys
import time
from types import SimpleNamespace
from unittest import mock

import pytest
from django.core import mail
from django.core.mail import EmailMessage, EmailMultiAlternatives, send_mail
from django.test import RequestFactory
from django.urls import reverse

from audit.models import AuditEvent
from comms import push, sms, testmail
from comms.models import Tester
from community.models import Role
from community.tests.factories import LotFactory, PersonFactory, make_member
from core import environment, fresh_mfa
from core.scoping import system_access
from core.tests.ops_pages import ops_page

pytestmark = pytest.mark.django_db

FALLBACK = "fallback-inbox@example.com"
OUTSIDER = "outsider@example.com"


@pytest.fixture
def test_system(settings):
    """The POC with demo data: the gate of View as a person is open, and the
    settings name the testers-only backend (as core/settings/production.py
    does there)."""
    settings.SEED_DEMO_ALLOWED = True
    settings.DEPLOYMENT_STAGE = "poc"
    settings.EMAIL_BACKEND = testmail.BACKEND
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_REDIRECT_ALL_TO = FALLBACK
    return settings


@pytest.fixture
def people():
    # Alice owns a home and reviews ARC requests (a staff role): her clicks'
    # mail for others comes to her (EXP-001, 0.63.0 review).
    alice = make_member(
        lots=[LotFactory()], roles=[Role.ARC_REVIEWER], email="alice.tester@example.com"
    )
    bob = make_member(board=True, email="bob.tester@example.com")
    owner = make_member(lots=[LotFactory()], email="carol.owner@example.com")
    Tester.objects.create(email="alice.tester@example.com", label="Alice", phone="+16105550101")
    Tester.objects.create(email="bob.tester@example.com", label="Bob", phone="+16105550102")
    return {"alice": alice, "bob": bob, "owner": owner}


def _recipients() -> list[str]:
    out = []
    for message in mail.outbox:
        out += [a.lower() for a in message.recipients()]
    return out


def _allowed() -> set[str]:
    return {"alice.tester@example.com", "bob.tester@example.com", FALLBACK}


# --- Where each email goes --------------------------------------------------------------


def test_a_testers_click_goes_to_their_own_inbox(test_system, people):
    request = RequestFactory().post("/x/")
    request.user = people["alice"]

    def view(req):
        send_mail("Your request", "Body", None, ["carol.owner@example.com"])
        return "ok"

    testmail.TesterCauseMiddleware(view)(request)
    assert len(mail.outbox) == 1
    message = mail.outbox[0]
    assert message.to == ["alice.tester@example.com"] and not message.cc and not message.bcc
    assert message.subject == "[TEST] Your request"  # owner 2026-12-03: prefix only
    assert "Owner" in message.body  # the banner names the original recipient's role
    assert message.body.startswith(testmail.BANNER_LINE)
    assert "you did what sent it" in message.body
    html = next(c for c, m in message.alternatives if m == "text/html")
    assert testmail.BANNER_LINE in html


def test_the_real_user_behind_a_demo_switch_is_the_one_who_clicked(test_system, people):
    request = RequestFactory().post("/x/")
    request.user = people["owner"]  # a persona
    request.demo_real_user = people["bob"]
    testmail.TesterCauseMiddleware(
        lambda r: send_mail("S", "B", None, ["carol.owner@example.com"])
    )(request)
    assert mail.outbox[0].to == ["bob.tester@example.com"]


def test_a_click_by_someone_not_on_the_list_falls_through(test_system, people):
    request = RequestFactory().post("/x/")
    request.user = people["owner"]
    testmail.TesterCauseMiddleware(
        lambda r: send_mail("S", "B", None, ["carol.owner@example.com"])
    )(request)
    assert mail.outbox[0].to == [FALLBACK]


def test_background_mail_goes_to_the_tester_who_created_the_item(test_system, people):
    from comms.models import Announcement, Audience
    from comms.tasks import email_announcement

    announcement = Announcement.objects.create(
        title="Water main", body="x", audience=Audience.MEMBERS, published_by=people["bob"]
    )
    job = SimpleNamespace(
        task_name=email_announcement.name, task_kwargs={"announcement_id": announcement.pk}
    )
    sent = testmail.job_middleware(
        lambda: email_announcement(announcement_id=announcement.pk),
        SimpleNamespace(job=job),
        None,
    )
    assert sent >= 3  # a mass mailing: one message per owner
    assert set(_recipients()) == {"bob.tester@example.com"}
    assert all("you created what it is about" in m.body for m in mail.outbox)


def test_mail_about_a_record_goes_to_its_creator(test_system, people):
    import datetime

    from core.email import mail_about
    from governance.models import Meeting, MeetingKind, MeetingStatus

    meeting = Meeting.objects.create(
        title="Annual meeting",
        kind=MeetingKind.ANNUAL,
        status=MeetingStatus.SCHEDULED,
        starts_at=datetime.datetime(2027, 4, 1, 19, tzinfo=datetime.UTC),
        created_by=people["alice"],
    )
    with mail_about("meeting_notice", meeting.pk):
        send_mail("Notice", "B", None, ["carol.owner@example.com", OUTSIDER])
    assert mail.outbox[0].to == ["alice.tester@example.com"]


def test_a_creator_through_a_person_and_a_parent_record(test_system, people):
    """An ARC request's applicant is a person whose login is a tester: mail
    about a record linked to it (``via``) finds them; a login is itself."""
    from arc import services as arc

    lot = LotFactory()
    alice = make_member(lots=[lot], email="alice2@example.com")
    Tester.objects.create(email="alice2@example.com")
    req = arc.create_request(lot=lot, title="Fence", description="Cedar fence", actor=alice)
    assert testmail.creator_user_id("arc.ArcRequest", req.pk) == alice.pk
    assert testmail.creator_user_id("accounts.User", people["bob"].pk) == people["bob"].pk
    assert testmail.creator_user_id("arc.ArcRequest", 999999) is None
    assert testmail.creator_user_id("no.Such", 1) is None


def test_every_registered_background_job_exists_with_its_id_argument():
    for name, (kwarg, label, via) in testmail.TASK_ITEMS.items():
        module, _, func = name.rpartition(".")
        task = getattr(importlib.import_module(module), func)
        assert task.name == name
        assert kwarg in inspect.signature(task.func).parameters, name
        from django.apps import apps

        model = apps.get_model(label)
        for part in [p for p in via.split("__") if p]:
            model = model._meta.get_field(part).related_model


def test_unknown_actor_goes_to_the_fallback(test_system, people):
    send_mail("Digest", "B", None, ["carol.owner@example.com"])
    assert mail.outbox[0].to == [FALLBACK]
    assert "fallback inbox" in mail.outbox[0].body


def test_mail_addressed_to_a_tester_reaches_them_without_a_click(test_system, people):
    send_mail("Your sign-in link", "B", None, ["Bob.Tester@example.com"])
    assert mail.outbox[0].to == ["bob.tester@example.com"]


def test_without_a_fallback_mail_for_nobody_is_dropped_and_logged_without_addresses(
    test_system, people, caplog
):
    test_system.EMAIL_REDIRECT_ALL_TO = ""
    with caplog.at_level("WARNING"):
        assert send_mail("S", "B", None, [OUTSIDER, "carol.owner@example.com"]) == 0
    assert mail.outbox == []
    record = next(r for r in caplog.records if r.getMessage() == "testmail.dropped")
    assert record.count == 1
    assert "@" not in caplog.text


def test_an_address_not_on_the_list_never_receives_cc_bcc_reply_to_or_headers(test_system, people):
    message = EmailMultiAlternatives(
        "Tricky",
        "Body",
        None,
        to=[OUTSIDER],
        cc=["cc-outsider@example.com"],
        bcc=["bcc-outsider@example.com", "alice.tester@example.com"],
        reply_to=["reply-outsider@example.com"],
        headers={
            "Cc": "hdr-cc@example.com",
            "Bcc": "hdr-bcc@example.com",
            "To": "hdr-to@example.com",
            "Reply-To": "hdr-reply@example.com",
            "Resent-To": "hdr-resent@example.com",
        },
    )
    message.attach("notes.txt", b"attached", "text/plain")
    message.attach_alternative("<html><body><p>Hi</p></body></html>", "text/html")
    message.send()
    assert len(mail.outbox) == 1
    out = mail.outbox[0]
    assert out.recipients() == ["alice.tester@example.com"]
    assert out.reply_to == []
    raw = out.message().as_string()
    for leak in (
        "hdr-cc@",
        "hdr-bcc@",
        "hdr-to@",
        "hdr-reply@",
        "hdr-resent@",
        "reply-outsider@",
        "Reply-To",
    ):
        assert leak not in raw.split("\n\n", 1)[0], leak  # not in the headers
    assert ("notes.txt", "attached", "text/plain") in [
        (a[0], a[1] if isinstance(a[1], str) else a[1].decode(), a[2]) for a in out.attachments
    ]
    assert "<body><div" in out.alternatives[0][0]  # the banner inside the body
    # The banner names every original recipient.
    for address in (OUTSIDER, "cc-outsider@example.com", "bcc-outsider@example.com"):
        assert address in out.body


def test_a_mass_mailing_reaches_only_allowed_addresses(test_system, people):
    to = [f"owner{i}@example.com" for i in range(30)]
    EmailMessage("Bulk", "B", None, to=to[:10], bcc=to[10:]).send()
    send_mail("One each", "B", None, ["a@example.com"])
    for address in to[:5]:
        send_mail("One each", "B", None, [address])
    assert set(_recipients()) <= _allowed()
    assert mail.outbox[0].subject == "[TEST] Bulk"  # owner 2026-12-03: prefix only
    banner = mail.outbox[0].body.split("-" * 60)[0]
    assert banner.count("\n  - ") == 30  # the banner still lists all 30 it was for


def test_a_tampered_route_is_refused_at_the_last_check(test_system, people):
    with mock.patch.object(testmail, "route", return_value=(OUTSIDER, testmail.FALLBACK)):
        assert send_mail("S", "B", None, ["carol.owner@example.com"]) == 0
    assert mail.outbox == []


def test_the_delivery_record_keeps_the_intended_recipient(test_system, people):
    from comms import bounces
    from comms.models import OutgoingEmail
    from core.scoping import system_access

    send_mail("S", "B", None, ["carol.owner@example.com"])
    with system_access("t"):
        row = OutgoingEmail.objects.get()
    assert bounces.address_hash("carol.owner@example.com") in row.address_hashes
    assert row.recipients == 1


def test_off_a_test_system_the_wrapper_sends_as_addressed(test_system, people):
    """A second guard: if the settings ever named it where the gate is closed,
    it behaves exactly like the normal backend."""
    test_system.SEED_DEMO_ALLOWED = False
    test_system.EMAIL_REDIRECT_ALL_TO = ""
    send_mail("S", "B", None, [OUTSIDER])
    assert mail.outbox[0].to == [OUTSIDER] and not mail.outbox[0].subject.startswith("[TEST")


# --- Production settings never load it --------------------------------------------------

PRODUCTION_ENV = {
    "DJANGO_SECRET_KEY": "testmail-check-only-" + "0123456789abcdef" * 3,
    "DJANGO_ALLOWED_HOSTS": "portal.example.org",
    "DATABASE_URL": "postgres://app:app@127.0.0.1:1/none",
    "DB_APP_ROLE": "app",
    "AUDIT_HASH_KEY": "k" * 40,
    "TRUSTED_PROXY_CIDRS": "172.30.50.10/32",
    "DJANGO_DEBUG": "false",
    "DOCUMENT_SCANNER": "clamd",
    "DOCUMENT_CLAMD_ADDRESS": "clamav:3310",
    "DOCUMENT_REQUIRE_CLEAN_SCAN": "true",
    "EMAIL_REDIRECT_ALL_TO": "",
}


def _restore_settings_modules(saved):
    """Put the settings modules back in sys.modules and as attributes of their
    packages (an import rebinds ``core.settings.base`` on ``core.settings``,
    which a later ``import core.settings.base as base`` would read)."""
    sys.modules.update(saved)
    for name, module in saved.items():
        parent, _, child = name.rpartition(".")
        if parent in sys.modules:
            setattr(sys.modules[parent], child, module)


def _load_production(**env):
    saved = {k: sys.modules.pop(k) for k in list(sys.modules) if k.startswith("core.settings.")}
    try:
        with mock.patch.dict("os.environ", {**PRODUCTION_ENV, **env}):
            return importlib.import_module("core.settings.production")
    finally:
        for k in [k for k in sys.modules if k.startswith("core.settings.")]:
            sys.modules.pop(k)
        _restore_settings_modules(saved)


@pytest.mark.parametrize("seed", ["true", "false"])
def test_production_settings_never_load_the_wrapper(seed):
    module = _load_production(DEPLOYMENT_STAGE="production", SEED_DEMO_ALLOWED=seed)
    assert module.EMAIL_BACKEND == "core.email.RedirectingBackend"
    assert testmail.MIDDLEWARE not in module.MIDDLEWARE
    assert not getattr(module, "PROCRASTINATE_ON_APP_READY", None)


def test_the_poc_settings_load_it():
    module = _load_production(DEPLOYMENT_STAGE="poc", SEED_DEMO_ALLOWED="true")
    assert module.EMAIL_BACKEND == testmail.BACKEND
    assert module.MIDDLEWARE[-1] == testmail.MIDDLEWARE
    assert module.PROCRASTINATE_ON_APP_READY == "comms.testmail.on_procrastinate_ready"


def test_the_elevation_guard_runs_before_the_tester_routing(test_system):
    """D164 and D163 together: on a test system role mail for a board member
    whose powers the elevation guard holds off still becomes the content-free
    notice first; the tester routing then delivers that notice only."""
    from django.utils import timezone

    from accounts.models import PhoneSignIn
    from community import services
    from community.models import SeatType
    from community.tests.factories import days_ago
    from core import elevation, policy
    from core.email import BOARD, KIND_HEADER
    from core.policy import SYSTEM
    from core.scoping import system_access

    user = make_member(lots=[LotFactory()], mfa=False, email="held.tester@example.com")
    Tester.objects.create(email="held.tester@example.com", label="Held")
    with system_access("t"):
        PhoneSignIn.objects.create(user=user, number="+12155550142", usable_from=timezone.now())
    services.record_board_seat(
        person=user.person, seat_type=SeatType.OWNER_ELECTED, term_start=days_ago(1), actor=SYSTEM
    )
    policy.invalidate_roles()
    mail.outbox.clear()
    EmailMessage(
        "Board business",
        "Pond contractor dispute 4471",
        None,
        [user.email],
        headers={KIND_HEADER: BOARD},
    ).send()
    assert [m.to for m in mail.outbox] == [["held.tester@example.com"]]
    body = mail.outbox[0].body
    assert elevation.ROLE_NOTICE_TEXT in body and "Pond contractor dispute" not in body
    assert mail.outbox[0].subject.startswith("[TEST")


def test_local_development_keeps_the_normal_backend():
    """Owner 2026-12-01: a developer's own machine sends only to Mailpit, so
    its mail is never routed to testers or dropped; the routing is the POC's."""
    saved = {k: sys.modules.pop(k) for k in list(sys.modules) if k.startswith("core.settings.")}
    try:
        with mock.patch.dict("os.environ", {"SEED_DEMO_ALLOWED": "true"}):
            module = importlib.import_module("core.settings.local")
    finally:
        for k in [k for k in sys.modules if k.startswith("core.settings.")]:
            sys.modules.pop(k)
        _restore_settings_modules(saved)
    assert module.SEED_DEMO_ALLOWED
    assert module.EMAIL_BACKEND == "core.email.RedirectingBackend"
    assert testmail.MIDDLEWARE not in module.MIDDLEWARE
    assert not getattr(module, "PROCRASTINATE_ON_APP_READY", None)


def test_the_system_check_refuses_the_wrapper_in_production(settings):
    from core.checks import testers_mail_only_on_test_systems

    settings.EMAIL_BACKEND = testmail.BACKEND
    settings.DEPLOYMENT_STAGE = "production"
    assert [e.id for e in testers_mail_only_on_test_systems(None)] == ["hoa.E005"]
    settings.DEPLOYMENT_STAGE = "poc"
    settings.SEED_DEMO_ALLOWED = True
    assert testers_mail_only_on_test_systems(None) == []


def test_the_worker_gets_the_job_middleware_once():
    app = SimpleNamespace(worker_defaults={"task_middleware": [print]})
    testmail.on_procrastinate_ready(app)
    testmail.on_procrastinate_ready(app)
    assert app.worker_defaults["task_middleware"] == [print, testmail.job_middleware]


# --- Push and texts ---------------------------------------------------------------------


class FakeSms(sms.SmsProvider):
    name = "fake"
    available = True

    def __init__(self):
        self.sent = []

    def send(self, to, body):
        self.sent.append((to, body))
        return sms.SendResult(ok=True)


def test_texts_go_to_the_clicking_testers_phone(test_system, people):
    fake = FakeSms()
    provider = testmail.wrap_sms(fake)
    with testmail.caused_by(people["alice"]):
        assert provider.send("+16105559999", "Water off").ok
    assert fake.sent == [("+16105550101", "[TEST] Water off")]


def test_texts_for_nobody_are_not_sent(test_system, people):
    fake = FakeSms()
    provider = testmail.wrap_sms(fake)
    assert not provider.send("+16105559999", "Water off").ok
    assert provider.send("610-555-0102", "Yours").ok  # a tester's own number
    assert fake.sent == [("+16105550102", "[TEST] Yours")]


def test_the_test_box_number_is_the_texts_fallback(test_system, people):
    test_system.ENVIRONMENT = "test"
    test_system.TEST_SMS_NUMBER = "+16105550199"
    fake = FakeSms()
    testmail.wrap_sms(fake).send("+16105559999", "x")
    assert fake.sent == [("+16105550199", "[TEST] x")]


def test_the_sms_provider_is_wrapped_on_test_systems_only(test_system):
    assert type(sms.provider()).__name__ == "TestersSmsProvider"
    test_system.SEED_DEMO_ALLOWED = False
    assert type(sms.provider()).__name__ == "SmsProvider"


@pytest.fixture
def push_on(settings):
    from comms import webpush
    from core.models import FeatureSetting

    public, private = webpush.generate_vapid_keys()
    settings.VAPID_PUBLIC_KEY = public
    settings.VAPID_PRIVATE_KEY = private
    FeatureSetting.objects.create(key="push", enabled=True)


def test_push_reaches_testers_devices_only(test_system, people, push_on):
    from comms.tests.test_pwa_push import UA_AUTH, UA_PUBLIC, FakeSender

    for i, who in enumerate(("alice", "owner")):
        push.subscribe(
            user=people[who],
            endpoint=f"https://fcm.googleapis.com/fcm/send/t{i}",
            p256dh=UA_PUBLIC,
            auth=UA_AUTH,
        )
    with testmail.caused_by(people["alice"]):
        assert testmail.push_user_ids([people["owner"].pk]) == [people["alice"].pk]
    assert testmail.push_user_ids([people["owner"].pk]) == []
    with (
        mock.patch("comms.tasks.send_push.defer") as defer,
        testmail.caused_by(people["alice"]),
        mock.patch("django.db.transaction.on_commit", side_effect=lambda f: f()),
    ):
        push.queue_for_users([people["owner"].pk], title="Update", link="/my-items/")
    assert defer.call_args.kwargs["user_ids"] == [people["alice"].pk]
    assert defer.call_args.kwargs["title"].startswith("[TEST] ")
    fake = FakeSender()
    with mock.patch("comms.push.sender", return_value=fake):
        counts = push.deliver([people["alice"].pk, people["owner"].pk], title="U", path="/x/")
    assert counts["sent"] == 1 and [e for e, _ in fake.sent] == [
        "https://fcm.googleapis.com/fcm/send/t0"
    ]


# --- Paper mail -------------------------------------------------------------------------


def test_paper_mail_is_test_mode_only_on_test_systems(test_system):
    assert environment.mail_live_refused()
    from comms import postgrid
    from core import credential_checks  # noqa: F401  (the key check uses the same guard)

    with mock.patch("core.credentials.get", return_value="live_sk_" + "TESTONLY0123456789"):
        cfg = postgrid.config()
    assert not cfg.configured and cfg.problem == environment.LIVE_MAIL_REFUSED
    test_system.SEED_DEMO_ALLOWED = False
    assert not environment.mail_live_refused()
    test_system.ENVIRONMENT = "test"
    assert environment.mail_live_refused()  # the test box keeps its own guard


# --- The Testers page -------------------------------------------------------------------


def _mfa(client, user):
    client.force_login(user)
    session = client.session
    session[fresh_mfa.SESSION_KEY] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


@pytest.fixture
def sysadmin():
    return make_member(roles=[Role.SYSADMIN], email="sys.admin@example.com")


def test_the_page_is_404_off_test_systems_for_everyone(client, settings, sysadmin):
    settings.SEED_DEMO_ALLOWED = False
    _mfa(client, sysadmin)
    assert client.get(reverse("testers")).status_code == 404
    assert (
        client.post(reverse("testers"), {"action": "add", "email": "x@example.com"}).status_code
        == 404
    )
    assert not Tester.objects.unscoped("test").exists()


@pytest.mark.parametrize("who", ["owner", "board", "manager", "auditor"])
def test_owners_and_the_board_are_refused(client, test_system, who):
    users = {
        "owner": lambda: make_member(lots=[LotFactory()]),
        "board": lambda: make_member(board=True),
        "manager": lambda: make_member(roles=[Role.MANAGER]),
        "auditor": lambda: make_member(roles=[Role.AUDITOR]),
    }
    _mfa(client, users[who]())
    assert client.get(reverse("testers")).status_code == 403
    response = client.post(reverse("testers"), {"action": "add", "email": "x@example.com"})
    assert response.status_code == 403
    assert not Tester.objects.unscoped("test").exists()


def test_a_sysadmin_needs_no_fresh_second_factor(client, test_system, sysadmin):
    """D168 (owner, 2026-12-01): managing testers is routine."""
    client.force_login(sysadmin)
    assert client.get(reverse("testers")).status_code == 200
    client.post(reverse("testers"), {"action": "add", "email": "x@example.com"})
    assert Tester.objects.unscoped("test").filter(email="x@example.com").exists()


def test_a_sysadmin_adds_and_removes_testers_audited_by_count_only(client, test_system, sysadmin):
    _mfa(client, sysadmin)
    page = client.get(reverse("testers")).content.decode()
    assert "Add a tester" in page and FALLBACK in page
    response = client.post(
        reverse("testers"),
        {
            "action": "add",
            "email": "New.Tester@example.com",
            "label": "Dee",
            "phone": "610-555-0123",
        },
    )
    assert response.status_code == 302
    row = Tester.objects.unscoped("test").get()
    assert row.email == "new.tester@example.com" and row.phone == "+16105550123"
    assert "new.tester@example.com" in client.get(reverse("testers")).content.decode()
    # A duplicate and a bad address are refused.
    client.post(reverse("testers"), {"action": "add", "email": "new.tester@EXAMPLE.com"})
    client.post(reverse("testers"), {"action": "add", "email": "not an address"})
    assert Tester.objects.unscoped("test").count() == 1
    client.post(reverse("testers"), {"action": "remove", "tester": str(row.pk)})
    assert not Tester.objects.unscoped("test").exists()
    events = list(AuditEvent.objects.filter(action__startswith="testers.").order_by("id"))
    assert [(e.action, e.metadata) for e in events] == [
        ("testers.added", {"count": 1}),
        ("testers.removed", {"count": 0}),
    ]
    for e in events:
        assert "@" not in str(e.metadata) and "example" not in str(e.metadata)


def test_the_service_refuses_without_the_gate_but_needs_no_fresh_check(test_system, sysadmin):
    stale = SimpleNamespace(user=sysadmin, session={}, META={}, path="/")
    testmail.add(actor=sysadmin, request=stale, email="x@example.com")  # D168
    test_system.SEED_DEMO_ALLOWED = False
    with pytest.raises(testmail.TesterError, match="only on test systems"):
        testmail.add(actor=sysadmin, request=stale, email="y@example.com")


def test_server_tasks_and_the_setup_wizard_show_testers_on_test_systems_only(
    client, test_system, sysadmin
):
    person = PersonFactory()
    assert person  # a community to set up
    _mfa(client, sysadmin)
    assert 'data-testid="testers-link"' in ops_page(client, "server_tasks").content.decode()
    board = make_member(board=True)
    client.force_login(board)
    page = client.get(reverse("setup_step", args=["server"])).content.decode()
    assert 'data-testid="setup-testers"' in page
    # Testers is the sysadmin's page (testers.manage): a board member is not sent to a 403
    # (0.60.0 walkthrough WALK-12872); the wizard names where it is instead.
    assert reverse("testers") not in page and "The system administrator keeps the list" in page
    test_system.SEED_DEMO_ALLOWED = False
    page = client.get(reverse("setup_step", args=["server"])).content.decode()
    assert 'data-testid="setup-testers"' not in page
    _mfa(client, sysadmin)
    assert 'data-testid="testers-link"' not in ops_page(client, "server_tasks").content.decode()


# --- Sign-in mail never goes to the tester who caused it (EXP-005, 0.57.0 review) ---------


def test_sign_in_mail_never_goes_to_the_tester_who_caused_it(test_system, people):
    """A tester who causes an invitation, a reset link or a code for another
    login does not get that login's way in: it goes to the addressed tester,
    else the fallback inbox."""
    from core.email import signin_mail

    request = RequestFactory().post("/x/")
    request.user = people["bob"]

    def view(req):
        with signin_mail():
            send_mail("Your invitation", "link", None, ["carol.owner@example.com"])
            send_mail("Your sign-in code", "123456", None, ["alice.tester@example.com"])
        send_mail("An ordinary notice", "B", None, ["carol.owner@example.com"])
        return "ok"

    testmail.TesterCauseMiddleware(view)(request)
    assert [m.to for m in mail.outbox] == [
        [FALLBACK],  # not Bob, who clicked
        ["alice.tester@example.com"],  # the addressed tester
        ["bob.tester@example.com"],  # ordinary mail still follows the click
    ]


def test_allauth_and_invitation_mail_is_marked_as_sign_in_mail(test_system, people):
    from accounts.adapter import AccountAdapter
    from accounts.models import Invitation
    from accounts.services import send_invitation_email

    request = RequestFactory().post("/x/")
    request.user = people["bob"]
    request.session = {}
    invitee = PersonFactory(email="dana.invitee@example.com")

    def view(req):
        from allauth.core import context

        with context.request_context(req):
            AccountAdapter(req).send_mail(
                "account/email/password_reset_key",
                "carol.owner@example.com",
                {"password_reset_url": "http://testserver/r/", "user": people["owner"]},  # nosec B105
            )
        from django.utils import timezone

        with system_access("t"):
            invitation = Invitation.objects.create(
                person=invitee,
                email=invitee.email,
                created_by=people["bob"],
                expires_at=timezone.now() + datetime.timedelta(days=7),
            )
        send_invitation_email(invitation.pk)
        return "ok"

    testmail.TesterCauseMiddleware(view)(request)
    assert mail.outbox and all(m.to == [FALLBACK] for m in mail.outbox)


# --- 0.63.0 review EXP-001: a homeowner tester gets only their own mail ------------------


@pytest.fixture
def homeowner_tester(people):
    hank = make_member(lots=[LotFactory()], email="hank.home@example.com")
    Tester.objects.create(email="hank.home@example.com", label="Hank", phone="+16105550103")
    return hank


def test_a_homeowner_testers_click_never_brings_them_the_boards_mail(
    test_system, people, homeowner_tester
):
    request = RequestFactory().post("/x/")
    request.user = homeowner_tester

    def view(req):
        send_mail("New ARC request", "Board wording", None, ["bob.tester@example.com"])
        send_mail("For the manager", "Internal", None, [OUTSIDER])
        send_mail("Your receipt", "Yours", None, ["hank.home@example.com"])
        return "ok"

    testmail.TesterCauseMiddleware(view)(request)
    to = [m.to for m in mail.outbox]
    # The board member's notice goes to the board member (a tester), the
    # other to the fallback; only the mail addressed to Hank reaches Hank.
    assert to == [["bob.tester@example.com"], [FALLBACK], ["hank.home@example.com"]]
    for message in mail.outbox[:2]:
        assert "hank.home" not in " ".join(message.recipients())


def test_background_mail_about_a_homeowner_testers_item_is_not_theirs(
    test_system, people, homeowner_tester
):
    from core.email import mail_about
    from governance.models import Meeting, MeetingKind, MeetingStatus

    meeting = Meeting.objects.create(
        title="Annual meeting",
        kind=MeetingKind.ANNUAL,
        status=MeetingStatus.SCHEDULED,
        starts_at=datetime.datetime(2027, 4, 1, 19, tzinfo=datetime.UTC),
        created_by=homeowner_tester,
    )
    with mail_about("meeting_notice", meeting.pk):
        send_mail("Notice", "B", None, ["bob.tester@example.com"])
    assert mail.outbox[0].to == ["bob.tester@example.com"]


def test_a_homeowner_testers_click_brings_them_no_texts_or_pushes_for_others(
    test_system, people, homeowner_tester
):
    fake = FakeSms()
    provider = testmail.wrap_sms(fake)
    with testmail.caused_by(homeowner_tester):
        assert not provider.send("+16105559999", "Board alert").ok
        assert provider.send("+16105550103", "Yours").ok
        assert testmail.push_user_ids([people["owner"].pk]) == []
        assert testmail.push_user_ids([homeowner_tester.pk]) == [homeowner_tester.pk]
    assert fake.sent == [("+16105550103", "[TEST] Yours")]


def test_board_and_staff_roles_count_and_owners_do_not(test_system, people, homeowner_tester):
    sysadmin = make_member(roles=[Role.SYSADMIN], email="sam.sys@example.com")
    manager = make_member(roles=[Role.MANAGER], email="mo.manager@example.com")
    auditor = make_member(roles=[Role.AUDITOR], email="al.audit@example.com")
    for staff in (people["alice"], people["bob"], sysadmin, manager, auditor):
        assert testmail.holds_board_or_staff_role(staff.pk)
    assert not testmail.holds_board_or_staff_role(homeowner_tester.pk)
    assert not testmail.holds_board_or_staff_role(None)


def test_a_held_back_tester_gets_no_role_mail_by_cause(test_system, people, monkeypatch):
    """Aikido #24 (D164): the elevation guard's hold applies to cause routing."""
    from core import elevation

    assert testmail.holds_board_or_staff_role(people["alice"].pk)
    monkeypatch.setattr(elevation, "mail_held", lambda user: True)
    assert not testmail.holds_board_or_staff_role(people["alice"].pk)


def test_the_testers_page_and_the_person_card_say_what_a_homeowner_tester_gets():
    from pathlib import Path

    words = "A homeowner"
    page = Path("templates/comms/testers.html").read_text()
    card = Path("templates/community/person_detail.html").read_text()
    assert "gets only the mail addressed to them" in page and words in page
    assert "gets only the mail addressed to them" in card
