"""Former owners who still owe on their dormant account (owner 2026-12-02):
the monthly statement (email with notice consent, else paper to their kept
mailing address, never the sold home; no address: a My item), and the
delinquency notices on the collection policy's schedule. The buyers never
see or get any of it. Fictional data only."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import papermail, print_mail
from comms.models import Mailing
from community import services as community
from community.models import Account, ContactProfile, GoverningRule, Person
from community.tests.factories import LotFactory, PersonFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from ledger import former_owners, statement_email
from ledger import services as ledger
from ledger.models import EntryKind, FormerOwnerNotice

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
TODAY = timezone.localdate()
FIXED_DAY = TODAY  # a run past midnight keeps the day it started on
KEPT = "5 New Place\nExampletown, PA 19001"
CITE = "Collection policy resolution (test)"


def _rule(key, value):
    with system_access("test"):
        GoverningRule.objects.update_or_create(
            key=key, defaults={"value": str(value), "citation": CITE}
        )


def _consent(person, yes=True):
    with system_access("test"):
        ContactProfile.objects.update_or_create(
            person=person,
            defaults={"electronic_notice_consent": yes, "consent_changed_at": timezone.now()},
        )


def _kept(person):
    with system_access("test"):
        ContactProfile.objects.update_or_create(
            person=person,
            defaults={
                "mail_to_home": False,
                "mail_street": "5 New Place",
                "mail_city": "Exampletown",
                "mail_state": "PA",
                "mail_zip": "19001",
            },
        )


def _items(user):
    from core.my_items import items_for

    return [i.title for i in items_for(user)]


@pytest.fixture
def w():
    lot = LotFactory(street_address="12 Juniper Court")
    seller = make_member(lots=[lot])
    with system_access("test"):
        seller_person = Person.objects.get(user=seller)
        seller_person.display_name = "Sam Seller"
        seller_person.save()
    # An unpaid charge from 60 days ago on the seller's account.
    ledger.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=20000,
        description="Fictional unpaid charge",
        posted_on=TODAY - datetime.timedelta(days=60),
        actor=SYSTEM,
    )
    buyer = make_member()
    with system_access("test"):
        buyer_person = Person.objects.get(user=buyer)
    community.transfer_lot(lot, new_owners=[buyer_person], transfer_date=TODAY, actor=SYSTEM)
    with system_access("test"):
        closed = Account.objects.get(lot=lot, closed_on__isnull=False)
    return {
        "lot": lot,
        "seller": seller,
        "seller_person": seller_person,
        "buyer": buyer,
        "buyer_person": buyer_person,
        "closed": closed,
        "board": make_member(board=True),
        "board2": make_member(board=True),
    }


def _policy():
    _rule("collections.first_notice_days", 30)
    _rule("collections.second_notice_days", 45)
    _rule("collections.final_notice_days", 60)
    _rule("collections.notice_days", 10)


def test_the_dormant_account_is_listed_for_its_former_owners_only(w):
    (account,) = former_owners.due_accounts()
    assert account == w["closed"]
    assert former_owners.former_owners(account) == [w["seller_person"]]
    s = former_owners.standing(account, TODAY)
    assert s.balance_cents == 20000 and s.past_due_cents == 20000


def test_the_monthly_statement_is_emailed_with_consent_once(w):
    _consent(w["seller_person"])
    mail.outbox = []
    statement_email.send_monthly_statements(year=TODAY.year, month=TODAY.month)
    (sent,) = [m for m in mail.outbox if "Statement of your account for" in m.subject]
    assert sent.to == [w["seller"].email]
    assert "$200.00 still due" in sent.body and sent.attachments[0][2] == "application/pdf"
    assert not [m for m in mail.outbox if w["buyer"].email in m.to and w["closed"].number in m.body]
    mail.outbox = []
    statement_email.send_monthly_statements(year=TODAY.year, month=TODAY.month)
    assert not [m for m in mail.outbox if "Statement of your account for" in m.subject]
    with system_access("test"):
        assert FormerOwnerNotice.objects.filter(kind="statement_email").count() == 1
    meta = AuditEvent.objects.get(action="ledger.former_owner_statement_emailed").metadata
    assert meta == {
        "account_id": w["closed"].pk,
        "period": TODAY.strftime("%Y-%m"),
        "recipients": 1,
    }


def test_without_consent_the_paper_statement_goes_to_the_kept_address(w, client):
    _consent(w["seller_person"], yes=False)
    _kept(w["seller_person"])
    s = former_owners.standing(w["closed"], TODAY)
    assert s.statement_due and not s.emailed
    assert "Send this month's statement to the former owners of 12 Juniper Court" in _items(
        w["board"]
    )
    client.force_login(w["board"])
    r = client.post(reverse("former_owner_step", args=[w["closed"].pk]), {"step": "statement"})
    assert r.status_code == 302
    with system_access("test"):
        mailing = Mailing.objects.get()
    (letter,) = papermail.letters(mailing)
    assert letter["address"] == KEPT and "Juniper" not in letter["address"]
    data, pages = papermail.letters_pdf(mailing, duplex=False)
    # The statement is the letter: no page before it says it is enclosed (#538).
    text = pdf_text(data)
    assert pages == 1 and "is enclosed" not in text
    assert "Statement of your account as of" in text and "Amount due: $" in text
    assert "How to pay" in text and KEPT.splitlines()[0] in text
    made = print_mail.service_letter(mailing, letter)
    assert made.own_page and print_mail.statement_problem(mailing, letter, made) == ""
    assert not former_owners.standing(w["closed"], TODAY).statement_due
    assert "Send this month's statement" not in " ".join(_items(w["board"]))


def test_no_address_and_no_email_notices_is_a_my_item_never_the_sold_home(w):
    _consent(w["seller_person"], yes=False)
    with system_access("test"):
        ContactProfile.objects.update_or_create(
            person=w["seller_person"], defaults={"mail_to_home": True}
        )
    assert former_owners.mail_address(w["seller_person"], w["closed"]) == ""
    s = former_owners.standing(w["closed"], TODAY)
    assert s.no_address == [w["seller_person"]] and not s.statement_due
    assert (
        "Add a mailing address for Sam Seller (former owner of 12 Juniper Court) to send their "
        "statement" in _items(w["board"])
    )


def test_the_notices_follow_the_policy_to_the_kept_address(w, client):
    _policy()
    _consent(w["seller_person"], yes=False)
    _kept(w["seller_person"])
    s = former_owners.standing(w["closed"], TODAY)
    assert s.next_key == "first" and s.due and s.days_past_due == 60
    assert "Send the first notice to the former owners of 12 Juniper Court" in _items(w["board"])
    result = former_owners.take_step(w["closed"], "first", actor=w["board"])
    with system_access("test"):
        mailing = Mailing.objects.get(pk=result.mailing_id)
    (letter,) = papermail.letters(mailing)
    assert letter["address"] == KEPT
    assert "$200.00" in mailing.body and "closed when the home was sold" in mailing.body
    assert papermail.has_enclosure(mailing)
    # The next notice waits the notice period after the first.
    s = former_owners.standing(w["closed"], TODAY)
    assert s.next_key == "second" and s.due_on == TODAY + datetime.timedelta(days=10)
    with pytest.raises(former_owners.FormerOwnerError):
        former_owners.take_step(w["closed"], "second", actor=w["board"])
    with pytest.raises(former_owners.FormerOwnerError):
        former_owners.take_step(w["closed"], "first", actor=w["board"])
    meta = AuditEvent.objects.get(action="ledger.former_owner_notice").metadata
    assert meta["kind"] == "first" and meta["letters"] == 1
    assert "Sam" not in str(meta) and "New Place" not in str(meta)


def test_a_notice_copy_is_emailed_with_consent_and_the_letter_still_posted(w):
    _policy()
    _consent(w["seller_person"])
    _kept(w["seller_person"])
    mail.outbox = []
    result = former_owners.take_step(w["closed"], "first", actor=w["board"])
    assert result.emailed == 1 and result.mailing_id
    (copy,) = [m for m in mail.outbox if m.to == [w["seller"].email]]
    assert copy.attachments[0][0] == "statement.pdf"


def test_the_buyer_gets_and_sees_nothing_about_it(w, client):
    _policy()
    _consent(w["seller_person"])
    _kept(w["seller_person"])
    mail.outbox = []
    statement_email.send_monthly_statements(year=TODAY.year, month=TODAY.month)
    former_owners.take_step(w["closed"], "first", actor=w["board"])
    assert not [
        m
        for m in mail.outbox
        if w["buyer"].email in m.to and "Statement of your account" in m.subject
    ]
    assert not [
        m for m in mail.outbox if w["buyer"].email in m.to and "notice" in m.subject.lower()
    ]
    client.force_login(w["buyer"])
    assert client.get(reverse("collections")).status_code in (403, 404)
    assert client.post(
        reverse("former_owner_step", args=[w["closed"].pk]), {"step": "second"}
    ).status_code in (403, 404)
    with system_access("test"):
        assert FormerOwnerNotice.objects.exists()
    assert not FormerOwnerNotice.objects.for_user(w["buyer"]).exists()
    assert not _items(w["buyer"]) or not any("former owner" in t for t in _items(w["buyer"]))


def test_a_paid_off_dormant_account_gets_nothing(w):
    _policy()
    _consent(w["seller_person"])
    ledger.record_payment(
        lot=w["lot"],
        amount_cents=20000,
        received_on=TODAY,
        account_id=w["closed"].pk,
        actor=w["board"],
    )
    with system_access("test"):
        assert ledger.balance(w["lot"].pk, account=w["closed"].pk) == 0
    assert former_owners.due_accounts() == []
    mail.outbox = []
    statement_email.send_monthly_statements(year=TODAY.year, month=TODAY.month)
    assert not [m for m in mail.outbox if "Statement of your account for" in m.subject]
    assert not [t for t in _items(w["board"]) if "former owner" in t]


def test_own_matters_are_refused(w, client):
    """The buyer on the board, or the seller on the board, never acts on it."""
    _policy()
    _consent(w["seller_person"], yes=False)
    _kept(w["seller_person"])
    from community.models import SeatType

    community.record_board_seat(
        person=w["buyer_person"],
        seat_type=SeatType.OWNER_ELECTED,
        term_start=TODAY - datetime.timedelta(days=30),
        actor=SYSTEM,
    )
    community.record_board_seat(
        person=w["seller_person"],
        seat_type=SeatType.OWNER_ELECTED,
        term_start=TODAY - datetime.timedelta(days=30),
        actor=SYSTEM,
    )
    for who in (w["buyer"], w["seller"]):
        with pytest.raises(former_owners.FormerOwnerError):
            former_owners.take_step(w["closed"], "first", actor=who)
        assert not [t for t in _items(who) if "former owners of 12 Juniper" in t]
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").count() == 2
    page = client
    page.force_login(w["board2"])
    html = page.get(reverse("collections")).content.decode()
    assert 'data-testid="former-owners"' in html and "former owner" in html


def test_a_month_whose_email_failed_is_sent_by_the_next_run(w, monkeypatch):
    """CodeRabbit sweep: the notice was kept before anything went out."""
    from django.core.mail import EmailMessage

    _consent(w["seller_person"])

    def fails(self, *a, **k):
        raise OSError("mail server away")

    with monkeypatch.context() as m:
        m.setattr(EmailMessage, "send", fails)
        assert former_owners.email_statements(year=TODAY.year, month=TODAY.month) == 0
    with system_access("test"):
        assert not FormerOwnerNotice.objects.filter(kind="statement_email").exists()
    told = "A statement did not reach a former owner of 12 Juniper Court"
    assert told in _items(w["board"])  # no address either (SIR-802)
    mail.outbox = []
    assert former_owners.email_statements(year=TODAY.year, month=TODAY.month) == 1
    assert told not in _items(w["board"])
    assert [m.to for m in mail.outbox] == [[w["seller"].email]]
    assert former_owners.email_statements(year=TODAY.year, month=TODAY.month) == 0


def test_a_failed_statement_email_goes_on_paper_when_there_is_an_address(w, monkeypatch):
    from django.core.mail import EmailMessage

    _consent(w["seller_person"])
    _kept(w["seller_person"])

    def fails(self, *a, **k):
        raise OSError("mail server away")

    monkeypatch.setattr(EmailMessage, "send", fails)
    for _run in (1, 2):  # once a month, however often it runs
        former_owners.email_statements(year=TODAY.year, month=TODAY.month)
        with system_access("test"):
            (notice,) = FormerOwnerNotice.objects.all()
        assert notice.kind == "statement" and notice.mailing_id
    assert Mailing.objects.unscoped("test").count() == 1
    # What the month's delivery record names, also when a later run writes it (SIR-6357).
    letter = (w["closed"].lot_id, [w["seller_person"].pk], notice.mailing_id)
    assert former_owners.statement_letters() == [letter]


def test_no_email_follows_the_months_paper_statement(w, monkeypatch):
    """#527: the emails failed and the statement went on paper; the next run of
    the month, with email working again, sent it a second time."""
    from django.core.mail import EmailMessage

    _consent(w["seller_person"])
    _kept(w["seller_person"])

    def fails(self, *a, **k):
        raise OSError("mail server away")

    with monkeypatch.context() as m:
        m.setattr(EmailMessage, "send", fails)
        former_owners.email_statements(year=TODAY.year, month=TODAY.month)
    mail.outbox = []
    assert former_owners.email_statements(year=TODAY.year, month=TODAY.month) == 0
    assert mail.outbox == []
    with system_access("test"):
        (notice,) = FormerOwnerNotice.objects.all()
        assert notice.kind == "statement"
    # Marked not sent, the letter reached nobody: the email may go.
    with system_access("test"):
        mailing = Mailing.objects.get(pk=notice.mailing_id)
    papermail.record_mailed(mailing, actor=w["board"], discard=True)
    assert former_owners.email_statements(year=TODAY.year, month=TODAY.month) == 1


def test_a_letter_that_cannot_be_made_never_sends_the_emails_again(w, monkeypatch):
    """#527, #542: the email that went stays on record, and the next run makes
    the letter for whom it missed."""
    from django.core.mail import EmailMessage

    second = PersonFactory(display_name="Pat Seller", email="pat@example.test")
    for person in (w["seller_person"], second):
        _consent(person)
        _kept(person)
    monkeypatch.setattr(former_owners, "former_owners", lambda a: [w["seller_person"], second])
    real = EmailMessage.send

    def one_fails(self, *a, **k):
        if self.to == ["pat@example.test"]:
            raise OSError("mailbox away")
        return real(self, *a, **k)

    monkeypatch.setattr(EmailMessage, "send", one_fails)
    with monkeypatch.context() as m:
        m.setattr(former_owners, "take_step", mock.Mock(side_effect=RuntimeError("stopped")))
        mail.outbox = []
        assert former_owners.email_statements(year=TODAY.year, month=TODAY.month) == 1
    with system_access("test"):
        (notice,) = FormerOwnerNotice.objects.all()
        assert notice.kind == "statement_email" and notice.missed == [second.pk]
    for _run in (1, 2):
        assert former_owners.email_statements(year=TODAY.year, month=TODAY.month) == 0
    assert len(mail.outbox) == 1
    with system_access("test"):
        kinds = sorted(n.kind for n in FormerOwnerNotice.objects.all())
        assert kinds == ["statement", "statement_email"]
    # Marked not sent, it is the board's to make again, never the next run's.
    (letter,) = former_owners.statement_letters()
    with system_access("test"):
        mailing = Mailing.objects.get(pk=letter[2])
    assert mailing.groups[0]["people"] == [second.pk]
    papermail.record_mailed(mailing, actor=w["board"], discard=True)
    assert former_owners.email_statements(year=TODAY.year, month=TODAY.month) == 0
    assert len(former_owners.statement_letters()) == 1


def test_a_paper_statement_marked_not_sent_can_be_made_again_that_month(w, client):
    """#538: one a month was the database's rule, sent or not."""
    _kept(w["seller_person"])
    first = former_owners.take_step(w["closed"], "statement", actor=w["board"])
    assert not former_owners.standing(w["closed"], TODAY).statement_due
    with pytest.raises(former_owners.FormerOwnerError, match="is sent"):
        former_owners.take_step(w["closed"], "statement", actor=w["board"])
    with system_access("test"):
        mailing = Mailing.objects.get(pk=first.mailing_id)
    papermail.record_mailed(mailing, actor=w["board"], discard=True)
    assert former_owners.standing(w["closed"], TODAY).statement_due
    assert former_owners.mail_statements(year=TODAY.year, month=TODAY.month) == 0  # by hand only
    client.force_login(w["board"])
    assert 'data-testid="former-statement"' in client.get(reverse("collections")).content.decode()
    second = former_owners.take_step(w["closed"], "statement", actor=w["board"])
    assert second.mailing_id not in (None, first.mailing_id)
    assert not former_owners.standing(w["closed"], TODAY).statement_due
    with pytest.raises(former_owners.FormerOwnerError, match="is sent"):
        former_owners.take_step(w["closed"], "statement", actor=w["board"])
    with system_access("test"):
        rows = FormerOwnerNotice.objects.filter(kind="statement").order_by("attempt")
        assert [r.attempt for r in rows] == [0, 1]


def test_a_click_after_the_letter_was_made_never_makes_a_second(w):
    """SIR-3103, SIR-3132: another request's letter came after this one's check."""
    _kept(w["seller_person"])
    before = former_owners.standing(w["closed"], TODAY)
    former_owners.take_step(w["closed"], "statement", actor=w["board"])
    sent, posted_to = former_owners._sent(w["closed"]), {w["seller_person"].pk}
    with (
        mock.patch.object(former_owners, "standing", return_value=before),
        # As they were before the other request's letter, then as they are under the lock.
        mock.patch.object(former_owners, "_sent", side_effect=[{}, sent]),
        mock.patch.object(former_owners, "_posted_to", side_effect=[set(), posted_to]),
        pytest.raises(former_owners.FormerOwnerError, match="sent already"),
    ):
        former_owners.take_step(w["closed"], "statement", actor=w["board"])
    with system_access("test"):
        assert Mailing.objects.count() == 1


def test_the_letter_for_someone_the_email_missed_can_be_made_again(w):
    """SIR-3102, SIR-3134."""
    _kept(w["seller_person"])
    _consent(w["seller_person"])
    assert not former_owners.standing(w["closed"], TODAY).statement_due
    with system_access("test"):
        FormerOwnerNotice.objects.create(
            account=w["closed"],
            kind=former_owners.STATEMENT_EMAIL,
            period=f"{TODAY:%Y-%m}",
            amount_cents=100,
            emailed=1,
            missed=[w["seller_person"].pk],
        )
    first = former_owners.take_step(w["closed"], "statement", actor=w["board"])
    assert not former_owners.standing(w["closed"], TODAY).statement_due
    with system_access("test"):
        mailing = Mailing.objects.get(pk=first.mailing_id)
    papermail.record_mailed(mailing, actor=w["board"], discard=True)
    assert former_owners.standing(w["closed"], TODAY).statement_due
    again = former_owners.take_step(w["closed"], "statement", actor=w["board"])
    assert again.mailing_id not in (None, first.mailing_id)


def test_a_sole_owner_the_email_missed_can_have_the_letter_made_again(w):
    """SIR-3161: an email that reached nobody leaves no row that names them."""
    _kept(w["seller_person"])
    _consent(w["seller_person"])
    month = {"year": TODAY.year, "month": TODAY.month}
    with mock.patch("django.core.mail.EmailMessage.send", side_effect=OSError("down")):
        former_owners.email_statements(**month)
    with system_access("test"):
        mailing = Mailing.objects.get()
        assert not FormerOwnerNotice.objects.filter(kind=former_owners.STATEMENT_EMAIL).exists()
    papermail.record_mailed(mailing, actor=w["board"], discard=True)
    assert former_owners.standing(w["closed"], TODAY).statement_due
    again = former_owners.take_step(w["closed"], "statement", actor=w["board"])
    assert again.mailing_id not in (None, mailing.pk)


def test_a_letter_is_listed_under_its_own_months_run(w):
    """#527: November's run, made in December, is not December's."""
    _kept(w["seller_person"])
    assert former_owners.mail_statements(year=2020, month=1) == 1
    (letter,) = former_owners.statement_letters()
    assert former_owners.statement_letters("2020-01") == [letter]
    assert former_owners.statement_letters("2020-02") == []
    with system_access("test"):
        mailing = Mailing.objects.get(pk=letter[2])
    assert papermail.enclosure_part(mailing) is not None  # still prints its statement


@pytest.mark.parametrize("address", [True, False])
def test_a_co_owners_letter_never_stops_the_one_for_a_failed_email(w, monkeypatch, address):
    """#520 SIR-503: one paper statement a month, so the co-owner whose email failed after it
    got neither."""
    from django.core.mail import EmailMessage

    with system_access("test"):
        other = PersonFactory(display_name="Pat Seller", email="pat@example.com")
    monkeypatch.setattr(former_owners, "former_owners", lambda a: [w["seller_person"], other])
    _consent(w["seller_person"])
    if address:
        _kept(w["seller_person"])
    _kept(other)
    now = {"year": TODAY.year, "month": TODAY.month}
    assert former_owners.mail_statements(**now) == 1  # Pat's
    sends = EmailMessage.send

    def fails(self, *a, **k):
        if w["seller"].email in self.to:
            raise OSError("mail server away")
        return sends(self, *a, **k)

    monkeypatch.setattr(EmailMessage, "send", fails)
    if not address:  # somebody else's email went, so the month is not run again
        _consent(other)
    for _run in (1, 2):
        former_owners.email_statements(**now)
    letters = [people for _lot, people, _id in former_owners.statement_letters()]
    told = [t for t in _items(w["board"]) if t.startswith("A statement did not reach")]
    if address:
        assert letters == [[other.pk], [w["seller_person"].pk]] and not told
    else:
        assert letters == [[other.pk]] and len(told) == 1
        # Known once a month, however often the run is repeated, until there is an address.
        with system_access("test"):
            (row,) = FormerOwnerNotice.objects.filter(kind="statement_again")
        assert row.mailing_id is None and row.missed == [w["seller_person"].pk]
        _kept(w["seller_person"])
        standing = former_owners.standing(w["closed"], TODAY)
        assert standing.statement_due and not standing.not_mailed


def test_a_second_letter_marked_not_sent_is_made_again_by_hand_only(w, monkeypatch):
    """#520: only for whom the email missed; the co-owner's own letter stands."""
    from django.core.mail import EmailMessage

    with system_access("test"):
        other = PersonFactory(display_name="Pat Seller", email="pat@example.com")
    monkeypatch.setattr(former_owners, "former_owners", lambda a: [w["seller_person"], other])
    _consent(w["seller_person"])
    _kept(w["seller_person"])
    _kept(other)
    now = {"year": TODAY.year, "month": TODAY.month}
    former_owners.mail_statements(**now)
    monkeypatch.setattr(EmailMessage, "send", mock.Mock(side_effect=OSError("away")))
    former_owners.email_statements(**now)
    assert not former_owners.standing(w["closed"], TODAY).statement_due
    second = former_owners.statement_letters()[1][2]
    with system_access("test"):
        mailing = Mailing.objects.get(pk=second)
    papermail.record_mailed(mailing, actor=w["board"], discard=True)
    former_owners.email_statements(**now)
    assert len(former_owners.statement_letters()) == 2  # never by itself
    assert former_owners.standing(w["closed"], TODAY).statement_due
    made = former_owners.take_step(w["closed"], "statement", actor=w["board"])
    with system_access("test"):
        groups = Mailing.objects.get(pk=made.mailing_id).groups
    assert [p for g in groups for p in g["people"]] == [w["seller_person"].pk]
    assert not former_owners.standing(w["closed"], TODAY).statement_due
    with pytest.raises(former_owners.FormerOwnerError):
        former_owners.take_step(w["closed"], "statement", actor=w["board"])


def test_a_letter_to_one_never_hides_another_nothing_reached(w, monkeypatch):
    """0.177.1 BUG-004, SIR-505: the newest row alone was read."""
    from django.core.mail import EmailMessage

    with system_access("test"):
        casey = PersonFactory(display_name="Casey Seller", email="casey@example.com")
        robin = PersonFactory(display_name="Robin Seller", email="robin@example.com")
    people = [w["seller_person"], casey, robin]
    monkeypatch.setattr(former_owners, "former_owners", lambda a: people)
    for person in people:
        _consent(person)
    _kept(w["seller_person"])
    monkeypatch.setattr(EmailMessage, "send", mock.Mock(side_effect=OSError("away")))
    former_owners.email_statements(year=TODAY.year, month=TODAY.month)
    assert former_owners.standing(w["closed"], TODAY).not_mailed
    _kept(casey)
    former_owners.take_step(w["closed"], "statement", actor=w["board"])
    now = former_owners.standing(w["closed"], TODAY)
    assert now.not_mailed and not now.statement_due and robin.pk in now.missed
    _kept(robin)
    assert former_owners.standing(w["closed"], TODAY).statement_due


def test_a_notice_without_a_mailing_address_stays_due(w, client):
    """The posted letter is the official notice: an email alone never counts as it."""
    _policy()
    _consent(w["seller_person"])
    mail.outbox = []
    with pytest.raises(former_owners.FormerOwnerError, match="must be mailed"):
        former_owners.take_step(w["closed"], "first", actor=w["board"])
    assert not mail.outbox and former_owners.standing(w["closed"]).next_key == "first"
    # Neither My items nor Collections offers the refused step (SIR-6356).
    [title] = [t for t in _items(w["board"]) if "12 Juniper Court" in t]
    assert title.startswith("Add a mailing address for Sam Seller")
    client.force_login(w["board"])
    page = client.get(reverse("collections")).content.decode()
    assert "Add a mailing address for Sam Seller" in page and "former-notice" not in page
    with system_access("test"):
        assert not FormerOwnerNotice.objects.exists()


def _two_sellers(w, monkeypatch, *, emailed):
    second = PersonFactory(display_name="Pat Seller", email="pat@example.test")
    for person in (w["seller_person"], second):
        _kept(person)
    for person in emailed(second):
        _consent(person)
    monkeypatch.setattr(former_owners, "former_owners", lambda a: [w["seller_person"], second])
    return second


def _letters_to():
    with system_access("test"):
        return [[p for g in m.groups for p in g["people"]] for m in Mailing.objects.order_by("pk")]


def test_the_other_owners_letter_is_no_letter_to_the_one_the_email_missed(w, monkeypatch):
    """#553: one co-owner's paper statement was made by hand; the other's email failed
    later that month, and nothing went to them."""
    second = _two_sellers(w, monkeypatch, emailed=lambda second: [second])
    first = former_owners.take_step(w["closed"], "statement", actor=w["board"])
    assert _letters_to() == [[w["seller_person"].pk]]
    assert not former_owners.standing(w["closed"], TODAY).statement_due
    with mock.patch("django.core.mail.EmailMessage.send", side_effect=OSError("down")):
        for _run in (1, 2):  # once, however often it runs
            former_owners.email_statements(year=TODAY.year, month=TODAY.month)
    assert _letters_to() == [[w["seller_person"].pk], [second.pk]]
    assert former_owners.mail_statements(year=TODAY.year, month=TODAY.month) == 0
    assert not former_owners.standing(w["closed"], TODAY).statement_due
    # Theirs marked not sent: made again by hand only, and for them alone.
    with system_access("test"):
        mailing = Mailing.objects.exclude(pk=first.mailing_id).get()
    papermail.record_mailed(mailing, actor=w["board"], discard=True)
    assert former_owners.standing(w["closed"], TODAY).statement_due
    former_owners.take_step(w["closed"], "statement", actor=w["board"])
    assert _letters_to()[2:] == [[second.pk]]
    with pytest.raises(former_owners.FormerOwnerError, match="is sent"):
        former_owners.take_step(w["closed"], "statement", actor=w["board"])


def test_a_statement_made_between_the_emails_and_their_letter_leaves_nobody_out(w, monkeypatch):
    """#553: a click on Collections before the letter for whom the emails missed."""
    second = _two_sellers(w, monkeypatch, emailed=lambda second: [second])
    real = former_owners._on_paper
    send = mock.Mock(side_effect=OSError("down"))

    def click_meanwhile(account, period):
        found = real(account, period)
        if send.called:  # the emails failed, and their letter is about to be made
            monkeypatch.setattr(former_owners, "_on_paper", real)
            former_owners.take_step(w["closed"], "statement", actor=w["board"])
        return found

    monkeypatch.setattr(former_owners, "_on_paper", click_meanwhile)
    with mock.patch("django.core.mail.EmailMessage.send", send):
        former_owners.email_statements(year=TODAY.year, month=TODAY.month)
    assert send.called and former_owners._on_paper is real
    to = _letters_to()
    assert to == [[w["seller_person"].pk], [second.pk]]


def test_the_run_tries_again_when_a_click_came_first(w, monkeypatch):
    """#553: both at the same moment: the run's letter was given up on."""
    second = _two_sellers(w, monkeypatch, emailed=lambda second: [second])
    real, tries = former_owners.take_step, []

    def step(*args, **kwargs):
        tries.append(1)
        if len(tries) == 1:
            raise former_owners.StatementJustMade("That was sent already.")
        return real(*args, **kwargs)

    monkeypatch.setattr(former_owners, "take_step", step)
    with mock.patch("django.core.mail.EmailMessage.send", side_effect=OSError("down")):
        former_owners.email_statements(year=TODAY.year, month=TODAY.month)
    assert len(tries) == 2 and second.pk in _letters_to()[0]


def test_after_a_sale_in_bankruptcy_a_person_decides_whether_to_write(w):
    """0.189.0 review EXP-001: the hold ended with the sale, the bankruptcy didn't."""
    from ledger.models_auto import CollectionHold

    CollectionHold.objects.create(
        lot=w["lot"], account_id=w["closed"].pk, recorded_by=w["board"], reason="bankruptcy"
    )
    _consent(w["seller_person"])
    now = {"year": TODAY.year, "month": TODAY.month}
    assert former_owners.email_statements(**now) == 0
    _consent(w["seller_person"], False)
    assert former_owners.mail_statements(**now) == 0
    CollectionHold.objects.create(
        lot=w["lot"], account_id=w["closed"].pk, recorded_by=w["board"], lifted=True
    )
    _consent(w["seller_person"])
    assert former_owners.email_statements(**now) == 1
