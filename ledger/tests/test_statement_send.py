"""Send one home's statement now (owner 2026-12-02): from the board's home
account page, by email, by mail or as each owner chose; today's statement
or a past month's; the recipients are exactly the monthly runs' (statement
email and paper statements); former owners never; another home's owner can
neither see nor trigger it (404); board and manager, never one's own home;
an append-only record on the home's page and an audit event with ids and
counts; a second send within minutes asks first; letters go through the
print-and-mail service when it is ready, else wait in Paper mail to print;
on the test system mail goes to testers only. All data is fictional."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import papermail
from comms.models import Mailing, MailingEvent, ProviderMailing, Tester
from community import services as community
from community.models import Account, ContactKind, ContactProfile, Person, Role
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from ledger import services as ledger
from ledger import statement_send
from ledger.models import StatementSend

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate


def _profile(user_or_person, **fields):
    with system_access("t"):
        person = (
            user_or_person
            if isinstance(user_or_person, Person)
            else Person.objects.get(user=user_or_person)
        )
        profile, _ = ContactProfile.objects.get_or_create(person=person)
        for k, v in fields.items():
            setattr(profile, k, v)
        profile.save()


def _letterhead():
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    profile.legal_name = "Example Farms HOA"
    profile.letterhead = "Example Farms HOA\n9 Office Park\nAnytown, PA 19380\ninfo@example.com"
    profile.save()


@pytest.fixture
def w():
    _letterhead()
    # The association mails statements, so a mail chooser gets paper only.
    community.set_rule(
        key="statements.paper_frequency", value="monthly", citation="t", actor=SYSTEM
    )
    lot = LotFactory(street_address="7 Example Lane\nAnytown, PA 19380")
    other = LotFactory(street_address="9 Other Lane\nAnytown, PA 19380")
    # Emma: signs in, statement emails on, email notices -> email.
    emma = make_member(lots=[lot], email="emma@example.test")
    _profile(emma, electronic_notice_consent=True)
    # Pat: signs in, chose mail for everything (0.86.0) -> paper.
    pat = make_member(lots=[lot], email="pat@example.test")
    _profile(pat, electronic_notice_consent=False, consent_changed_at=timezone.now())
    # Nora: on the deed with no login -> paper.
    nora = PersonFactory(display_name="Nora Nologin")
    community.record_ownership(person=nora, lot=lot, start_date=days_ago(300), actor=SYSTEM)
    # Neil: signs in, chose email for everything -> email (one choice, 0.86.0).
    neil = make_member(lots=[lot], email="neil@example.test")
    _profile(neil, electronic_notice_consent=True, consent_changed_at=timezone.now())
    # Vera: a view-only contact with a login who chose email -> email (as the
    # monthly email; 0.88.0: only the email choice brings the statement email).
    vera = make_member(email="vera@example.test")
    _profile(vera, electronic_notice_consent=True, consent_changed_at=timezone.now())
    with system_access("t"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
        community.add_account_contact(
            account,
            person=Person.objects.get(user=vera),
            kind=ContactKind.VIEW_ONLY,
            start_date=days_ago(30),
            actor=SYSTEM,
        )
    ledger.post_charge(
        lot=lot,
        kind="other_charge",
        amount_cents=4500,
        description="Gate fob",
        posted_on=days_ago(40),
        actor=SYSTEM,
    )
    return {
        "board": make_member(board=True, email="board@example.test"),
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "lot": lot,
        "other": other,
        "other_owner": make_member(lots=[other]),
        "emma": emma,
        "pat": pat,
        "neil": neil,
        "vera": vera,
        "account": account,
    }


def _plan(w, channel, period="current"):
    return statement_send.plan(w["lot"], channel=channel, period=period, actor=w["board"])


def _emails(plan):
    return sorted(r["email"] for r in plan.emails)


def _letter_names(plan):
    return sorted(n for g in plan.letters for n in g["names"])


# --- Who gets it ----------------------------------------------------------------------------


def test_recipients_match_the_monthly_runs(w):
    from community.services import paper_statement_groups
    from ledger.statement_email import recipients

    chosen = _plan(w, "chosen")
    assert _emails(chosen) == sorted(r.email for r in recipients(w["account"]))
    assert _emails(chosen) == ["emma@example.test", "neil@example.test", "vera@example.test"]
    bulk = paper_statement_groups(lot_ids=[w["lot"].pk])
    assert _letter_names(chosen) == sorted(n for g in bulk for n in g["names"])
    assert [g["address"] for g in chosen.letters] == [g["address"] for g in bulk]


def test_each_channel_is_honored(w):
    email = _plan(w, "email")
    assert _emails(email) == [
        "emma@example.test",
        "neil@example.test",
        "vera@example.test",
    ]
    assert not email.letters
    post = _plan(w, "mail")
    assert not post.emails
    # Every owner on the deed, one letter per address; contacts never get letters.
    assert len(post.letters) == 1
    names = _letter_names(post)
    assert "Nora Nologin" in names and len(names) == 4
    assert all("Vera" not in n for n in names)


def test_the_notice_choice_is_respected(w):
    chosen = _plan(w, "chosen")
    with system_access("t"):
        pat = Person.objects.get(user=w["pat"]).display_name
        neil = Person.objects.get(user=w["neil"]).display_name
    letters = _letter_names(chosen)
    assert pat in letters and "Nora Nologin" in letters
    assert "emma@example.test" not in [g["address"] for g in chosen.letters]
    # One channel per person: Neil chose email, so no letter for him.
    assert neil not in letters and "neil@example.test" in _emails(chosen)
    assert chosen.left_out == []


def test_former_owners_never_get_it(w):
    buyer = PersonFactory(display_name="Bo Buyer")
    community.transfer_lot(lot=w["lot"], new_owners=[buyer], transfer_date=TODAY(), actor=SYSTEM)
    for channel in ("chosen", "email", "mail"):
        plan = _plan(w, channel)
        assert "emma@example.test" not in _emails(plan)
        assert "Nora Nologin" not in _letter_names(plan)
        assert plan.account.pk != w["account"].pk
    assert _letter_names(_plan(w, "mail")) == ["Bo Buyer"]


def test_a_sale_recorded_while_it_is_being_sent_stops_it(w, monkeypatch):
    """The people are chosen, then the home is sold: the sellers never get the
    buyers' statement (CodeRabbit sweep)."""
    planned = _plan(w, "email")
    assert planned.emails
    buyer = PersonFactory(display_name="Bo Buyer")
    community.transfer_lot(lot=w["lot"], new_owners=[buyer], transfer_date=TODAY(), actor=SYSTEM)
    monkeypatch.setattr(statement_send, "plan", lambda lot, **kw: planned)
    with pytest.raises(statement_send.StatementSendError, match="sold a moment ago"):
        statement_send.send(w["lot"], channel="email", period="current", actor=w["board"])
    assert not mail.outbox and not StatementSend.objects.unscoped("t").exists()


# --- Sending ---------------------------------------------------------------------------------


def test_board_sends_by_email_with_the_statement_attached(w, client):
    client.force_login(w["board"])
    page = client.get(reverse("lot_statement_send", args=[w["lot"].pk]) + "?channel=email")
    assert (
        page.status_code == 200 and 'data-testid="statement-send-confirm"' in page.content.decode()
    )
    assert not mail.outbox and not StatementSend.objects.unscoped("t").exists()
    reply = client.post(
        reverse("lot_statement_send", args=[w["lot"].pk]),
        {"channel": "email", "period": "current"},
    )
    assert reply.status_code == 302
    assert sorted(m.to[0] for m in mail.outbox) == [
        "emma@example.test",
        "neil@example.test",
        "vera@example.test",
    ]
    _name, data, kind = mail.outbox[0].attachments[0]
    assert kind == "application/pdf" and "Account statement" in pdf_text(data)
    assert "7 Example Lane" in mail.outbox[0].body
    with system_access("t"):
        rec = StatementSend.objects.get()
    assert rec.channel == "email" and rec.emailed == 3 and rec.letters == 0
    assert rec.sent_by == w["board"]
    ev = AuditEvent.objects.get(action="ledger.statement_sent")
    assert ev.metadata["send_id"] == rec.pk and ev.metadata["emailed"] == 3
    assert "@" not in str(ev.metadata)
    page = client.get(reverse("lot_ledger", args=[w["lot"].pk])).content.decode()
    assert 'data-testid="statement-sends-log"' in page
    assert "sent by email to 3 people" in page


def test_a_past_month_is_that_months_statement(w):
    month = (TODAY().replace(day=1) - datetime.timedelta(days=1)).strftime("%Y-%m")
    statement_send.send(w["lot"], channel="email", period=month, actor=w["board"])
    _name, data, _kind = mail.outbox[0].attachments[0]
    text = pdf_text(data)
    assert "Summary for the period" in text
    with system_access("t"):
        assert StatementSend.objects.get().period == month
    with pytest.raises(statement_send.StatementSendError):
        statement_send.plan(w["lot"], channel="email", period="1999-01", actor=w["board"])


def test_without_a_service_the_mail_waits_in_paper_mail(w):
    result = statement_send.send(w["lot"], channel="mail", period="current", actor=w["board"])
    assert result["post"] == "paper" and result["letters"] == 1 and not mail.outbox
    with system_access("t"):
        mailing = Mailing.objects.get(pk=result["mailing_id"])
        assert not MailingEvent.objects.filter(mailing=mailing).exists()
    data, _pages = papermail.letters_pdf(mailing, duplex=False)
    text = pdf_text(data)
    assert "is enclosed" not in text and "Account statement" in text
    assert "ready to print" in statement_send.result_message(result)
    (row,) = statement_send.history(w["lot"].pk)
    assert "waiting in Paper mail" in row["post"]


@pytest.mark.parametrize("period", ["past", "current"])
def test_a_letter_printed_after_a_sale_names_the_owners_as_at_the_send(w, period):
    """Review BUG-004 (0.64.0): the enclosed statement names the account's
    owners as at the send (ids kept on the Paper mail record), never the
    home's owners when it prints."""
    key = (
        (TODAY().replace(day=1) - datetime.timedelta(days=1)).strftime("%Y-%m")
        if period == "past"
        else "current"
    )
    result = statement_send.send(w["lot"], channel="mail", period=key, actor=w["board"])
    with system_access("t"):
        mailing = Mailing.objects.get(pk=result["mailing_id"])
    spec = mailing.shared_values[papermail.ENCLOSURE]
    assert spec["people"] and all(isinstance(i, int) for i in spec["people"])
    buyer = PersonFactory(display_name="Bo Buyer")
    community.transfer_lot(lot=w["lot"], new_owners=[buyer], transfer_date=TODAY(), actor=SYSTEM)
    paras, _margin = statement_send.enclosure_paragraphs(spec)
    text = str(paras)
    assert "Bo Buyer" not in text
    assert "Nora Nologin" in text
    data, _pages = papermail.letters_pdf(mailing, duplex=False)
    assert "Bo Buyer" not in pdf_text(data)


def test_a_letter_prepared_before_the_snapshot_names_the_accounts_own_owners(w):
    """A spec with no ``people`` (made before 0.64.0) falls back to the
    account's owners, not the home's owners at print time."""
    spec = statement_send.enclosure_spec(w["account"], "current", TODAY())
    spec.pop("people")
    buyer = PersonFactory(display_name="Bo Buyer")
    community.transfer_lot(lot=w["lot"], new_owners=[buyer], transfer_date=TODAY(), actor=SYSTEM)
    text = str(statement_send.enclosure_paragraphs(spec)[0])
    assert "Bo Buyer" not in text and "Nora Nologin" in text


@pytest.fixture
def service(settings, monkeypatch, w):
    from comms import postgrid
    from comms.tests.test_print_mail import TEST_KEY, FakePostGrid
    from core import features
    from operations import services as ops

    settings.POSTGRID_API_KEY = TEST_KEY
    fake = FakePostGrid()
    monkeypatch.setattr(postgrid, "transport", fake)
    features.set_feature("print_mail_service", True, actor=SYSTEM)
    ops.save_category(code="5350", name="Postage", actor=w["board"])
    return fake


def test_with_the_service_in_test_mode_nothing_is_mailed(w, service, client):
    client.force_login(w["board"])
    page = client.get(
        reverse("lot_statement_send", args=[w["lot"].pk]) + "?channel=mail"
    ).content.decode()
    assert "PostGrid in test mode" in page and "Estimated cost" in page
    result = statement_send.send(w["lot"], channel="mail", period="current", actor=w["board"])
    assert result["post"] == "service_test"
    with system_access("t"):
        sent = ProviderMailing.objects.get(mailing_id=result["mailing_id"])
    assert not sent.live and service.letters()
    (row,) = statement_send.history(w["lot"].pk)
    assert "test mode" in row["post"]


def test_the_test_system_never_mails_live(w, service, settings):
    from comms import print_mail
    from comms.tests.test_print_mail import LIVE_KEY

    settings.ENVIRONMENT = "test"
    settings.POSTGRID_API_KEY = LIVE_KEY
    plan = _plan(w, "mail")
    assert not plan.service["ready"] and plan.service["problem"]
    assert not print_mail.service_ready(enclosure=True)[0]


def test_on_the_test_system_email_goes_to_testers_only(w, client, settings):
    from comms import testmail

    settings.SEED_DEMO_ALLOWED = True
    settings.DEPLOYMENT_STAGE = "poc"
    settings.EMAIL_BACKEND = testmail.BACKEND
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_REDIRECT_ALL_TO = ""
    settings.MIDDLEWARE = [*settings.MIDDLEWARE, testmail.MIDDLEWARE]
    Tester.objects.create(email="board@example.test", label="Board tester")
    client.force_login(w["board"])
    client.post(
        reverse("lot_statement_send", args=[w["lot"].pk]),
        {"channel": "email", "period": "current"},
    )
    assert mail.outbox
    assert {a.lower() for m in mail.outbox for a in m.recipients()} == {"board@example.test"}


def test_a_second_send_within_minutes_asks_first(w, client):
    statement_send.send(w["lot"], channel="email", period="current", actor=w["board"])
    with pytest.raises(statement_send.SentRecently):
        statement_send.send(w["lot"], channel="email", period="current", actor=w["board"])
    client.force_login(w["board"])
    url = reverse("lot_statement_send", args=[w["lot"].pk])
    reply = client.post(url, {"channel": "email", "period": "current"})
    assert reply.status_code == 302 and "again=1" in reply["Location"]
    page = client.get(reply["Location"]).content.decode()
    assert 'data-testid="statement-send-recent"' in page and "Send again" in page
    client.post(url, {"channel": "email", "period": "current", "again": "1"})
    with system_access("t"):
        assert StatementSend.objects.count() == 2
    events = AuditEvent.objects.filter(action="ledger.statement_sent").order_by("id")
    assert [e.metadata["again"] for e in events] == [False, True]


def test_the_record_is_append_only(w):
    statement_send.send(w["lot"], channel="email", period="current", actor=w["board"])
    with system_access("t"):
        rec = StatementSend.objects.get()
        rec.emailed = 9
        with pytest.raises(AppendOnlyError):
            rec.save()
        with pytest.raises(AppendOnlyError):
            rec.delete()
        with pytest.raises(AppendOnlyError):
            StatementSend.objects.all().update(emailed=0)


# --- Who may --------------------------------------------------------------------------------


def test_the_manager_may_send(w, client):
    client.force_login(w["manager"])
    reply = client.post(
        reverse("lot_statement_send", args=[w["lot"].pk]),
        {"channel": "chosen", "period": "current"},
    )
    assert reply.status_code == 302
    with system_access("t"):
        assert StatementSend.objects.get().sent_by == w["manager"]
    page = client.get(reverse("lot_ledger", args=[w["lot"].pk])).content.decode()
    assert 'data-testid="send-statement"' in page


def test_the_auditor_may_not(w, client):
    client.force_login(w["auditor"])
    url = reverse("lot_statement_send", args=[w["lot"].pk])
    assert client.get(url).status_code == 403
    assert client.post(url, {"channel": "email"}).status_code == 403
    page = client.get(reverse("lot_ledger", args=[w["lot"].pk])).content.decode()
    assert 'data-testid="send-statement"' not in page


def test_another_homes_owner_can_neither_see_nor_trigger_it(w, client):
    statement_send.send(w["lot"], channel="email", period="current", actor=w["board"])
    mail.outbox.clear()
    client.force_login(w["other_owner"])
    url = reverse("lot_statement_send", args=[w["lot"].pk])
    assert client.get(url + "?channel=email").status_code == 404
    assert client.post(url, {"channel": "email", "period": "current"}).status_code == 404
    assert not mail.outbox
    with system_access("t"):
        assert StatementSend.objects.count() == 1
    assert not StatementSend.objects.for_user(w["other_owner"]).exists()
    assert not StatementSend.objects.for_user(w["emma"]).exists()
    # Their own home: still not a permission they hold.
    own = reverse("lot_statement_send", args=[w["other"].pk])
    assert client.post(own, {"channel": "email"}).status_code == 403


def test_never_on_ones_own_home(w, client):
    member = make_member(board=True, lots=[w["other"]])
    with pytest.raises(statement_send.StatementSendError):
        statement_send.send(w["other"], channel="mail", period="current", actor=member)
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()
    client.force_login(member)
    page = client.get(reverse("lot_statement_send", args=[w["other"].pk])).content.decode()
    assert 'data-testid="own-home-note"' in page and "statement-send-go" not in page
    ledger_page = client.get(reverse("lot_ledger", args=[w["other"].pk])).content.decode()
    assert 'data-testid="send-statement"' not in ledger_page
    with system_access("t"):
        assert not StatementSend.objects.exists()


@pytest.mark.parametrize(
    "mail_class,certified,receipt",
    [("first_class", False, None), ("certified", True, False), ("certified_receipt", True, True)],
)
def test_statement_mail_class_is_kept_with_the_letters(w, mail_class, certified, receipt):
    """0.71.0 (owner 2026-12-04): Send by paper mail asks the class."""
    result = statement_send.send(
        w["lot"], channel="mail", period="current", mail_class=mail_class, actor=w["board"]
    )
    with system_access("t"):
        mailing = Mailing.objects.get(pk=result["mailing_id"])
    assert papermail.certified(mailing) is certified
    assert (mailing.shared_values or {}).get(papermail.RECEIPT) is receipt
    event = AuditEvent.objects.filter(action="ledger.statement_sent").latest("pk")
    assert event.metadata["mail_class"] == mail_class


def test_statement_mail_class_unknown_is_refused(w):
    with pytest.raises(statement_send.StatementSendError):
        statement_send.send(
            w["lot"], channel="mail", period="current", mail_class="pigeon", actor=w["board"]
        )


def test_statement_mail_class_on_the_confirm_page(w, client):
    client.force_login(w["board"])
    page = client.get(
        reverse("lot_statement_send", args=[w["lot"].pk]) + "?channel=mail"
    ).content.decode()
    assert "Certified with return receipt + First-Class" in page
    client.post(
        reverse("lot_statement_send", args=[w["lot"].pk]),
        {"channel": "mail", "period": "current", "mail_class": "certified"},
    )
    with system_access("t"):
        mailing = Mailing.objects.latest("pk")
    assert papermail.certified(mailing)


def test_a_sale_recorded_ahead_keeps_the_sellers_account_until_its_date(w):
    """CodeRabbit sweep (ledger-money-2): until a sale recorded ahead takes
    effect, the statement sent is the sellers' account, not the buyer's."""
    buyer = PersonFactory(display_name="Fay Future")
    community.transfer_lot(
        lot=w["lot"],
        new_owners=[buyer],
        transfer_date=TODAY() + datetime.timedelta(days=10),
        actor=SYSTEM,
    )
    assert statement_send.current_account(w["lot"]).pk == w["account"].pk
    plan = _plan(w, "mail")
    assert plan.account.pk == w["account"].pk
    assert "Fay Future" not in _letter_names(plan)
    # The mailed page is the full account statement, not the period statement
    # of a home already sold (release 0.158 review BUG-004).
    spec = statement_send.enclosure_spec(w["account"], "current", TODAY())
    w["account"].refresh_from_db()
    assert w["account"].closed_on is not None
    kinds = [p[0] for p in statement_send.enclosure_paragraphs(spec)[0]]
    from ledger import letters

    full = letters.statement_paragraphs(w["lot"], as_of=TODAY(), recipient=("", ""))[0]
    assert kinds == [p[0] for p in full if p[0] != "address"]
    # With the seller's own account number, never the buyer's (#461).
    page = str(statement_send.enclosure_paragraphs(spec)[0])
    with system_access("t"):
        buyers = Account.objects.get(lot=w["lot"], closed_on__isnull=True)
    assert w["account"].number in page
    assert buyers.number not in page
