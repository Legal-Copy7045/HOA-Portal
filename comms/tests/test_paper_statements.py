"""Paper statements (0.55): who gets paper and who gets email (one delivery
choice per person since 0.86.0, never both), the period batch (frequency,
only homes with an amount due or activity, once per period), the printable
batch with its cover list, the paper mail log per home, My items, My profile and
access. Synthetic data."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import paper_statements, papermail
from comms.models import Mailing, MailingKind
from community import services as community
from community.models import ContactProfile, Person, Role
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from ledger import services as ledger

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()


def _profile(person, **fields):
    with system_access("test"):
        profile, _ = ContactProfile.objects.get_or_create(person=person)
        for k, v in fields.items():
            setattr(profile, k, v)
        profile.save()
    return profile


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


def _rule(key, value):
    community.set_rule(key=key, value=value, citation="Board policy 1", actor=SYSTEM)


def _charge(lot, cents, board, on=None):
    ledger.post_charge(
        lot=lot,
        kind="other_charge",
        amount_cents=cents,
        description="Gate fob",
        posted_on=on or TODAY,
        actor=SYSTEM,
    )


@pytest.fixture
def w():
    board = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    lots = [
        LotFactory(street_address=f"{n} Example Lane\nAnytown, PA 19380") for n in (1, 2, 3, 4, 5)
    ]
    # 1: an owner with no login (never signs in) -> paper.
    nologin = PersonFactory(display_name="Nora Nologin")
    community.record_ownership(person=nologin, lot=lots[0], start_date=days_ago(100), actor=SYSTEM)
    # 2: signs in and chose email -> email only (0.88.0: never answered is paper).
    emailed = make_member(lots=[lots[1]])
    _profile(_person(emailed), electronic_notice_consent=True, consent_changed_at=timezone.now())
    # 3: signs in, chose mail for notices, statements and letters -> paper only.
    post = make_member(lots=[lots[2]])
    _profile(_person(post), electronic_notice_consent=False, consent_changed_at=timezone.now())
    # 4: signs in, chose email for everything -> email only.
    chose_email = make_member(lots=[lots[3]])
    _profile(
        _person(chose_email), electronic_notice_consent=True, consent_changed_at=timezone.now()
    )
    # 5: chose email but has no login -> email at the email on file (D-NOLOGIN,
    # owner 2026-12-17: a login is the owner's choice).
    no_login_email = PersonFactory(display_name="Ed Email")
    community.record_ownership(
        person=no_login_email, lot=lots[4], start_date=days_ago(100), actor=SYSTEM
    )
    _profile(no_login_email, electronic_notice_consent=True, consent_changed_at=timezone.now())
    for lot in lots:
        _charge(lot, 2500, board)
    return {
        "board": board,
        "manager": manager,
        "lots": lots,
        "emailed": emailed,
        "post": post,
        "chose_email": chose_email,
    }


def _homes(groups):
    return {g["lot"].pk for g in groups}


def test_who_gets_paper_and_who_gets_email(w):
    from community.services import paper_statement_groups
    from ledger.statement_email import recipients

    _rule("statements.paper_frequency", "monthly")
    lots = w["lots"]
    assert _homes(paper_statement_groups()) == {lots[0].pk, lots[2].pk}
    # The email: homes 2 and 4 (a login that chose email) and 5 (chose email,
    # no login: the email on file, D-NOLOGIN).
    from ledger.accounts import current_account_id

    def emailed(lot):
        with system_access("t"):
            from community.models import Account

            return bool(recipients(Account.objects.get(pk=current_account_id(lot.pk))))

    assert [emailed(lot) for lot in lots] == [False, True, False, True, True]
    # One channel per person: no home is in both lists.
    both = {lot.pk for lot in lots if emailed(lot)} & _homes(paper_statement_groups())
    assert both == set()


def test_tenants_contacts_and_former_owners_never_get_paper(w):
    from community.services import paper_statement_groups

    with system_access("t"):
        from community.models import Ownership

        own = Ownership.objects.active().get(lot=w["lots"][0])
    buyer = PersonFactory(display_name="Bo Buyer")
    community.transfer_lot(lot=w["lots"][0], new_owners=[buyer], transfer_date=TODAY, actor=SYSTEM)
    names = [n for g in paper_statement_groups() for n in g["names"]]
    assert "Nora Nologin" not in names and "Bo Buyer" in names
    assert own.person.display_name == "Nora Nologin"


def test_always_on_monthly_by_default_and_a_stored_off_reads_as_monthly(w):
    """0.88.0 (owner 2026-12-08): without email consent everything is mailed,
    so paper statements are always on; the setting is only how often."""
    from community.models import GoverningRule

    assert paper_statements.frequency() == "monthly"
    assert paper_statements.status() is not None
    GoverningRule.objects.update_or_create(
        key="statements.paper_frequency", defaults={"value": "off"}
    )
    assert paper_statements.frequency() == "monthly"
    with pytest.raises(ValueError):
        _rule("statements.paper_frequency", "off")


def test_periods_monthly_and_quarterly():
    p = paper_statements.period_for(datetime.date(2026, 11, 30), "monthly")
    assert p["key"] == "2026-11" and p["start"] == datetime.date(2026, 11, 1)
    q = paper_statements.period_for(datetime.date(2026, 11, 30), "quarterly")
    assert q["key"] == "2026-Q4" and q["end"] == datetime.date(2026, 12, 31)
    assert paper_statements.label_of("2026-Q4") == "October to December 2026"
    assert paper_statements.label_of("2026-11") == "November 2026"


def test_batch_only_homes_with_a_balance_owed(w):
    _rule("statements.paper_frequency", "monthly")
    lots = w["lots"]
    # Home 1 pays in full: this month's payment is activity, but nothing is
    # owed, so by default it gets no paper statement (owner 2026-12-07).
    ledger.record_payment(lot=lots[0], amount_cents=2500, received_on=TODAY, actor=w["board"])
    mailing = paper_statements.prepare(actor=w["manager"])
    assert mailing.kind == MailingKind.STATEMENT
    assert mailing.statement_period == f"{TODAY:%Y-%m}"
    assert {g["lot"] for g in mailing.groups} == {lots[2].pk}
    assert AuditEvent.objects.filter(action="mailing.created", target_id=str(mailing.pk)).exists()


def test_quiet_home_is_left_out_unless_the_rule_says_every_home(w):
    _rule("statements.paper_frequency", "monthly")
    quiet_lot = LotFactory(street_address="9 Quiet Court")
    quiet = PersonFactory(display_name="Quinn Quiet")
    community.record_ownership(person=quiet, lot=quiet_lot, start_date=days_ago(100), actor=SYSTEM)
    period = paper_statements.current()
    assert quiet_lot.pk not in _homes(paper_statements.recipients(period))
    _rule("statements.paper_every_home", "true")
    assert quiet_lot.pk in _homes(paper_statements.recipients(period))


def test_by_default_only_homes_with_a_balance_owed_get_paper(w):
    """Owner 2026-12-07: "Monthly statements only for people with a balance
    by default, all by option." A paid-up home with this month's activity
    gets no paper statement unless the board chose every paper home."""
    from ledger.services import balance

    _rule("statements.paper_frequency", "monthly")
    period = paper_statements.current()
    with system_access("t"):
        every = {g["lot"].pk for g in community.paper_statement_groups()}
        owing = {lot_id for lot_id in every if balance(lot_id) > 0}
    homes = _homes(paper_statements.recipients(period))
    assert homes == owing
    _rule("statements.paper_every_home", "true")
    assert _homes(paper_statements.recipients(period)) == every


def test_the_old_due_or_activity_rule_is_retired():
    from community import rules

    assert "statements.paper_only_due_or_activity" in rules.RETIRED
    assert "statements.paper_only_due_or_activity" not in rules.REGISTRY
    spec = rules.REGISTRY["statements.paper_every_home"]
    assert spec.default == "false" and spec.group == "Notices"


def test_one_batch_per_period_unless_marked_not_sent(w):
    _rule("statements.paper_frequency", "quarterly")
    first = paper_statements.prepare(actor=w["board"])
    with pytest.raises(papermail.PaperMailError, match="already prepared"):
        paper_statements.prepare(actor=w["board"])
    papermail.record_mailed(first, actor=w["board"], discard=True)
    second = paper_statements.prepare(actor=w["board"])
    assert second.pk != first.pk and second.statement_period == first.statement_period


def test_owner_cannot_prepare(w):
    from django.core.exceptions import PermissionDenied

    _rule("statements.paper_frequency", "monthly")
    with pytest.raises(PermissionDenied):
        paper_statements.prepare(actor=w["emailed"])


def test_batch_pdf_has_cover_list_and_each_statement(w, client):
    _rule("statements.paper_frequency", "monthly")
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    profile.remit_to = "PO Box 77\nAnytown, PA 19380"
    profile.save()
    mailing = paper_statements.prepare(actor=w["board"])
    client.force_login(w["manager"])
    response = client.get(reverse("paper_mail_letters", args=[mailing.pk]))
    assert response.status_code == 200
    text = pdf_text(response.content)
    assert text.count("Account statement as of") == 2
    assert f"Statements for {TODAY:%B %Y}" in text and "do not mail it" in text
    assert "Nora Nologin" in text and "1 Example Lane" in text
    assert "How to pay" in text and "PO Box 77" in text and "To pay, mail a check." in text
    # Home 2 gets the email only: no paper statement for it.
    assert "2 Example Lane" not in text
    assert AuditEvent.objects.filter(action="mailing.printed").exists()
    # Duplex: every statement starts on a front side.
    _data, pages = papermail.letters_pdf(mailing, duplex=True)
    assert pages % 2 == 0
    # The detail page lists the homes and offers envelopes and labels.
    page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert 'data-testid="statement-homes"' in page and "Cover list and statements" in page


def test_paper_mail_log_per_home_and_mailed(w, client):
    _rule("statements.paper_frequency", "monthly")
    mailing = paper_statements.prepare(actor=w["board"])
    papermail.record_mailed(mailing, actor=w["manager"], mailed_on=TODAY)
    log = paper_statements.for_lot(w["lots"][0].pk)
    assert [r["mailing"].pk for r in log] == [mailing.pk]
    assert log[0]["event"].mailed_on == TODAY
    assert paper_statements.for_lot(w["lots"][1].pk) == []
    client.force_login(w["board"])
    page = client.get(reverse("lot_ledger", args=[w["lots"][0].pk])).content.decode()
    assert 'data-testid="paper-statements-log"' in page and "Mailed" in page


def test_paper_mail_page_prepares_the_batch(w, client):
    _rule("statements.paper_frequency", "monthly")
    client.force_login(w["manager"])
    page = client.get(reverse("paper_mail")).content.decode()
    assert 'data-testid="paper-statements"' in page and "Prepare the statements for" in page
    response = client.post(reverse("paper_mail_statements"))
    mailing = Mailing.objects.unscoped("t").get(kind=MailingKind.STATEMENT)
    assert response.status_code == 302
    assert response["Location"] == reverse("paper_mail_detail", args=[mailing.pk])


def test_owner_gets_403_on_the_prepare_url(w, client):
    _rule("statements.paper_frequency", "monthly")
    client.force_login(w["emailed"])
    assert client.post(reverse("paper_mail_statements")).status_code == 403
    assert not Mailing.objects.unscoped("t").filter(kind=MailingKind.STATEMENT).exists()


def test_my_items_says_when_the_batch_is_due(w):
    from core.my_items import items_for

    _rule("statements.paper_frequency", "monthly")
    titles = [i.title for i in items_for(w["manager"])]
    assert any(t.startswith("Prepare the paper statements for") for t in titles)
    paper_statements.prepare(actor=w["board"])
    titles = [i.title for i in items_for(w["manager"])]
    assert not any(t.startswith("Prepare the paper statements for") for t in titles)
    owner_titles = [i.title for i in items_for(w["emailed"])]
    assert not any("paper statements" in t for t in owner_titles)


def test_my_item_waits_for_the_months_charge(w):
    _rule("statements.paper_frequency", "monthly")
    _rule("dues.monthly_cents", "4500")
    assert paper_statements.due_item() is None  # no monthly charge posted yet
    ledger.post_monthly_assessments(year=TODAY.year, month=TODAY.month, actor=w["board"])
    assert paper_statements.due_item() is not None


def test_my_profile_has_one_delivery_choice_and_no_separate_statement_boxes(w, client):
    client.force_login(w["emailed"])
    page = client.get(reverse("my_profile")).content.decode()
    assert "Also mail me a paper statement" not in page
    assert 'name="statement_paper"' not in page and 'name="statement_emails"' not in page
    assert 'data-testid="statement-follows-choice"' in page
    client.post(reverse("my_profile"), {"section": "notices", "choice": "post"})
    from community.services import paper_statement_groups

    _rule("statements.paper_frequency", "monthly")
    assert w["lots"][1].pk in _homes(paper_statement_groups())


def test_my_items_asks_only_when_the_batch_would_hold_a_letter(w, django_assert_max_num_queries):
    """0.88.0 review: "Prepare the paper statements" shows only when
    ``prepare`` would make a batch: a paper home that owes (by default), or
    any paper home when the board chose every one; in a few queries."""
    from comms.papermail import PaperMailError
    from ledger.services import homes_owing

    _rule("statements.paper_frequency", "monthly")
    lots = {lot.pk for lot in w["lots"]}
    assert homes_owing(lots) == lots  # the fixture's gate fob on every home
    with django_assert_max_num_queries(12):
        assert paper_statements.due_item() is not None
    for lot in w["lots"]:  # paid off: nobody owes
        ledger.post_credit(lot=lot, amount_cents=2500, description="Paid", actor=w["board"])
    assert homes_owing(lots) == set()
    assert paper_statements.recipients(paper_statements.current()) == []
    assert paper_statements.due_item() is None
    with pytest.raises(PaperMailError):
        paper_statements.prepare(actor=w["board"])
    _rule("statements.paper_every_home", "true")
    assert paper_statements.due_item() is not None  # every paper home
    assert paper_statements.prepare(actor=w["board"])
    assert paper_statements.due_item() is None  # prepared


def test_batch_printed_after_a_sale_shows_the_sellers_account_not_the_buyers(w, client):
    """Aikido #53: a batch prepared before a sale closes but printed after it
    keeps the account saved at prepare, so the seller is never mailed the
    buyer's account number, charges or balance."""
    _rule("statements.paper_frequency", "monthly")
    mailing = paper_statements.prepare(actor=w["board"])
    lot = w["lots"][0]
    saved = next(g for g in mailing.groups if g["lot"] == lot.pk)
    assert saved["account"]
    buyer = PersonFactory(display_name="Bea Buyer")
    community.transfer_lot(
        lot,
        new_owners=[buyer],
        actor=w["board"],
    )
    # The buyer's new account gets a charge the seller must never see.
    ledger.post_charge(
        lot=lot,
        kind="other_charge",
        amount_cents=98765,
        description="Buyer only fee",
        posted_on=TODAY,
        actor=SYSTEM,
    )
    client.force_login(w["manager"])
    response = client.get(reverse("paper_mail_letters", args=[mailing.pk]))
    text = pdf_text(response.content)
    assert "Nora Nologin" in text
    assert "Buyer only fee" not in text and "987.65" not in text
    # The print-service path prints the same pinned account.
    letter = next(x for x in papermail._letters(mailing) if x["lot"].pk == lot.pk)
    assert paper_statements.letter_account(mailing, letter) == saved["account"]
    _kind, paras, _margin = paper_statements.statement_part(mailing, letter)
    assert "Buyer only fee" not in str(paras)


def test_a_batch_saved_before_accounts_were_pinned_uses_the_account_on_its_date(w):
    _rule("statements.paper_frequency", "monthly")
    mailing = paper_statements.prepare(actor=w["board"])
    lot = w["lots"][0]
    from ledger.accounts import current_account_id

    old = [{"lot": g["lot"], "people": g["people"]} for g in mailing.groups]
    mailing.groups = old  # as a batch saved before 0.118 (never saved: append-only)
    letter = next(x for x in papermail._letters(mailing) if x["lot"].pk == lot.pk)
    assert paper_statements.letter_account(mailing, letter) == current_account_id(lot.pk)
