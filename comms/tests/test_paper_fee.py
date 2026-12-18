"""The board's paper statement fee (D-PAPERFEE, owner 2026-12-17): off by
default; statements only, never official notices or letters; charged when a
statement is recorded mailed to an owner on paper who asked for a statement
every month ("charged if the HO opts to receive a statement by mail each
month, as opposed to electronically"), never to owners who did not ask; the
price shown where they ask; every statement that carries it prints the "get
these by email" box with the fee."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import paper_fee, paper_statements, papermail
from comms.models import Mailing, MailingKind, PaperMailFee
from community import services as community
from community.models import ContactProfile, Person, Role
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from ledger import services as ledger
from ledger.models import LedgerEntry

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()
RESOLUTION = "Board resolution 2027-02"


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


def _rule(key, value, citation="Board policy 1"):
    community.set_rule(key=key, value=value, citation=citation, actor=SYSTEM)


def _fee(cents="200", starts=None):
    _rule(paper_fee.FEE_RULE, cents, RESOLUTION)
    _rule(paper_fee.FROM_RULE, (starts or days_ago(10)).isoformat(), RESOLUTION)


@pytest.fixture
def w():
    board = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    lots = [
        LotFactory(street_address=f"{n} Example Lane\nAnytown, PA 19380") for n in (1, 2, 3, 4, 5)
    ]
    # 1: an owner with no login who never answered -> a paper statement, free.
    nologin = PersonFactory(display_name="Nora Nologin")
    community.record_ownership(person=nologin, lot=lots[0], start_date=days_ago(100), actor=SYSTEM)
    # 2: chose email and signs in -> no paper at all.
    emailed = make_member(lots=[lots[1]])
    _profile(_person(emailed), electronic_notice_consent=True, consent_changed_at=timezone.now())
    # 3: chose paper and asked for a statement every month -> pays.
    post = make_member(lots=[lots[2]])
    _profile(
        _person(post),
        electronic_notice_consent=False,
        consent_changed_at=timezone.now(),
        statement_every_month=True,
    )
    # 4: chose email but has no login -> a paper statement, never the fee.
    chose_email = PersonFactory(display_name="Ed Email")
    community.record_ownership(
        person=chose_email, lot=lots[3], start_date=days_ago(100), actor=SYSTEM
    )
    _profile(chose_email, electronic_notice_consent=True, consent_changed_at=timezone.now())
    # 5: chose paper, did not ask for every month -> statements when owing, free.
    plain = make_member(lots=[lots[4]])
    _profile(_person(plain), electronic_notice_consent=False, consent_changed_at=timezone.now())
    for lot in lots:
        ledger.post_charge(
            lot=lot,
            kind="other_charge",
            amount_cents=2500,
            description="Gate fob",
            posted_on=TODAY,
            actor=SYSTEM,
        )
    _rule("statements.paper_frequency", "monthly")
    return {
        "board": board,
        "manager": manager,
        "lots": lots,
        "post": post,
        "emailed": emailed,
        "plain": plain,
    }


def _fees(lot):
    with system_access("t"):
        return list(
            LedgerEntry.objects.filter(lot=lot, description__startswith="Paper statement fee")
        )


# --- Off by default and the board's resolution -------------------------------------------


def test_no_fee_until_the_board_sets_amount_day_and_resolution(w):
    assert paper_fee.current() is None
    mailing = paper_statements.prepare(actor=w["board"])
    papermail.record_mailed(mailing, actor=w["manager"], mailed_on=TODAY)
    assert not PaperMailFee.objects.unscoped("t").exists()
    # The amount alone is not enough: the first day is needed too.
    _rule(paper_fee.FEE_RULE, "200", RESOLUTION)
    assert paper_fee.current() is None
    _rule(paper_fee.FROM_RULE, TODAY.isoformat(), RESOLUTION)
    fee = paper_fee.current()
    assert fee.cents == 200 and fee.citation == RESOLUTION


def test_the_fee_and_its_day_need_the_board_resolution():
    with pytest.raises(community.CommunityError):
        community.set_rule(key=paper_fee.FEE_RULE, value="200", citation="", actor=SYSTEM)
    with pytest.raises(community.CommunityError):
        community.set_rule(
            key=paper_fee.FROM_RULE, value=TODAY.isoformat(), citation="", actor=SYSTEM
        )


def test_a_typo_sized_fee_is_refused():
    with pytest.raises(community.CommunityError):
        _rule(paper_fee.FEE_RULE, "250000", RESOLUTION)


def test_an_owner_cannot_set_the_fee(w):
    from django.core.exceptions import PermissionDenied

    with pytest.raises((PermissionDenied, community.CommunityError)):
        community.set_rule(
            key=paper_fee.FEE_RULE, value="200", citation=RESOLUTION, actor=w["post"]
        )


# --- Statements only ----------------------------------------------------------------------


def test_every_mailing_kind_is_classified_and_only_statements_ever_charge():
    for kind in MailingKind.values:
        doc = paper_fee.document_of(Mailing(kind=kind))
        assert doc == "" or doc in paper_fee.BY_KEY, kind
    officials = [d.key for d in paper_fee.DOCUMENTS if d.official]
    assert {"meeting", "budget", "special_assessment", "voting", "invitation", "resale"} <= set(
        officials
    )
    assert [d.key for d in paper_fee.DOCUMENTS if not d.official] == [paper_fee.STATEMENTS]
    assert paper_fee.UNCLEAR == ()
    fee = paper_fee.Fee(cents=200, starts=TODAY, citation=RESOLUTION)
    for key in officials:
        assert not fee.applies_to(key)
    assert fee.applies_to(paper_fee.STATEMENTS)


def test_a_meeting_notice_or_an_announcement_is_never_charged(w):
    from comms import owner_comms, services

    _fee()
    meeting = Mailing(
        kind=MailingKind.MEETING,
        groups=[{"lot": w["lots"][2].pk, "people": [_person(w["post"]).pk]}],
    )
    assert paper_fee.letter_words(meeting, meeting.groups[0]) == ()
    assert not paper_fee.optional_for(meeting)
    assert paper_fee.on_mailed(meeting, TODAY) == 0
    comm = services.draft_mailed_announcement(
        title="Spring newsletter", body="Gardens and goings-on.", actor=w["manager"]
    )
    owner_comms.approve(comm, actor=w["board"])
    mailing = Mailing.objects.unscoped("t").get(pk=owner_comms.release_of(comm).mailing_id)
    assert paper_fee.document_of(mailing) == "letters" and not paper_fee.optional_for(mailing)


# --- Charging on statements --------------------------------------------------------------


def test_only_owners_who_asked_for_monthly_paper_statements_are_charged(w):
    _fee()
    mailing = paper_statements.prepare(actor=w["board"])
    papermail.record_mailed(mailing, actor=w["manager"], mailed_on=TODAY)
    lots = w["lots"]
    assert len(_fees(lots[2])) == 1  # chose paper and asked for every month
    assert _fees(lots[0]) == []  # never answered, no login: statement, free
    assert _fees(lots[4]) == []  # chose paper, did not ask: statement, free
    assert _fees(lots[1]) == []  # chose email: no paper at all
    assert _fees(lots[3]) == []  # chose email, no login: paper statement, no fee
    entry = _fees(lots[2])[0]
    assert entry.amount_cents == 200 and entry.kind == "other_charge"
    assert entry.description == f"Paper statement fee ({RESOLUTION})"
    assert entry.posted_by_id is None
    rows = PaperMailFee.objects.unscoped("t").filter(mailing=mailing)
    assert rows.count() == 1 and {r.document for r in rows} == {paper_fee.STATEMENTS}
    assert AuditEvent.objects.filter(action="mailing.paper_fee_charged").count() == 1
    assert paper_fee.charged_for(mailing)["cents"] == 200


def test_asking_then_switching_to_email_is_never_charged(w):
    _fee()
    _profile(_person(w["post"]), electronic_notice_consent=True)
    mailing = paper_statements.prepare(actor=w["board"])
    papermail.record_mailed(mailing, actor=w["manager"], mailed_on=TODAY)
    assert _fees(w["lots"][2]) == []


def test_a_board_member_marking_their_own_homes_statement_still_charges_by_rule(w):
    _fee()
    board_home = LotFactory(street_address="9 Example Lane\nAnytown, PA 19380")
    with system_access("t"):
        me = Person.objects.get(user=w["board"])
    community.record_ownership(person=me, lot=board_home, start_date=days_ago(50), actor=SYSTEM)
    _profile(
        me,
        electronic_notice_consent=False,
        consent_changed_at=timezone.now(),
        statement_every_month=True,
    )
    mailing = paper_statements.prepare(actor=w["manager"])
    papermail.record_mailed(mailing, actor=w["board"], mailed_on=TODAY)
    assert len(_fees(board_home)) == 1


def test_not_sent_and_mailed_before_the_start_day_charge_nothing(w):
    _fee(starts=TODAY + datetime.timedelta(days=30))
    first = paper_statements.prepare(actor=w["board"])
    papermail.record_mailed(first, actor=w["manager"], mailed_on=TODAY)
    assert not PaperMailFee.objects.unscoped("t").exists()
    _rule(paper_fee.FROM_RULE, days_ago(5).isoformat(), RESOLUTION)
    _rule("statements.paper_frequency", "quarterly")
    second = paper_statements.prepare(actor=w["board"])
    papermail.record_mailed(second, actor=w["manager"], discard=True)
    assert not PaperMailFee.objects.unscoped("t").exists()


def test_a_charge_that_cannot_post_never_blocks_the_mailing(w, monkeypatch):
    _fee()
    mailing = paper_statements.prepare(actor=w["board"])

    def refuse(**_kw):
        raise ledger.LedgerError("closed month")

    monkeypatch.setattr(ledger, "post_charge", refuse)
    event = papermail.record_mailed(mailing, actor=w["manager"], mailed_on=TODAY)
    assert event.mailed_on == TODAY
    assert not PaperMailFee.objects.unscoped("t").exists()
    assert AuditEvent.objects.filter(action="mailing.paper_fee_skipped").count() == 1


def test_owners_never_see_the_fee_records_only_the_charge(w):
    _fee()
    mailing = paper_statements.prepare(actor=w["board"])
    papermail.record_mailed(mailing, actor=w["manager"], mailed_on=TODAY)
    assert not PaperMailFee.objects.for_user(w["post"]).exists()
    assert (
        LedgerEntry.objects.for_user(w["post"])
        .filter(description__startswith="Paper statement fee")
        .count()
        == 1
    )
    # Another owner's charge stays out of sight (cross-owner).
    assert (
        not LedgerEntry.objects.for_user(w["plain"])
        .filter(description__startswith="Paper statement fee")
        .exists()
    )


# --- Every fee-bearing statement says so -------------------------------------------------


def test_each_charged_statement_prints_the_fee_in_the_email_box(w, client):
    _fee()
    mailing = paper_statements.prepare(actor=w["board"])
    client.force_login(w["manager"])
    text = pdf_text(client.get(reverse("paper_mail_letters", args=[mailing.pk])).content)
    assert text.count("Avoid the fee: get statements by email") == 1
    assert text.count("added $2.00 to your account") == 1
    # The others keep the ordinary box.
    assert "Save the association money" in text
    page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert 'data-testid="paper-fee-expected"' in page and "$2.00" in page


def test_before_the_start_day_statements_say_when_the_fee_starts(w, client):
    start = TODAY + datetime.timedelta(days=30)
    _fee(starts=start)
    mailing = paper_statements.prepare(actor=w["board"])
    client.force_login(w["manager"])
    text = pdf_text(client.get(reverse("paper_mail_letters", args=[mailing.pk])).content)
    assert f"From {start:%B} {start.day}, {start.year}, each monthly paper statement adds" in text


# --- Obvious where owners ask ------------------------------------------------------------


def test_the_delivery_choice_itself_carries_no_fee(w, client):
    _fee()
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    page = client.get(reverse("notice_choice")).content.decode()
    assert 'data-testid="paper-fee-warning"' not in page and "$2.00" not in page


def test_no_fee_is_a_complete_answer_in_the_setup_guide():
    """Blank (no fee) never holds up the board's setup."""
    from community.rules import rules_needing_attention

    keys = {spec.key for spec in rules_needing_attention()}
    assert not keys & {paper_fee.FEE_RULE, paper_fee.FROM_RULE}


# --- The notice period (owner 2026-12-17: turn it on in 60 days, warn until then) -------


def test_a_future_fee_warns_owners_who_asked_until_they_dismiss_it(w, client):
    start = TODAY + datetime.timedelta(days=60)
    _fee(starts=start)
    client.force_login(w["post"])
    page = client.get(reverse("home")).content.decode()
    assert 'data-testid="paper-fee-notice"' in page
    assert f"From {start:%B} {start.day}, {start.year}, paper statements cost $2.00" in page
    assert "Dismiss" in page
    response = client.post(
        reverse("mfa_reminder_dismiss", args=["paper_fee"]), {"next": reverse("home")}
    )
    assert response.status_code == 302
    assert 'data-testid="paper-fee-notice"' not in client.get(reverse("home")).content.decode()
    # My profile still says so where they asked.
    assert 'data-testid="paper-fee-warning"' in client.get(reverse("my_profile")).content.decode()


def test_no_dashboard_warning_for_owners_who_did_not_ask_or_once_in_force(w, client):
    _fee(starts=TODAY + datetime.timedelta(days=60))
    for who in ("emailed", "plain"):
        client.force_login(w[who])
        assert 'data-testid="paper-fee-notice"' not in client.get(reverse("home")).content.decode()
    client.force_login(w["post"])
    assert 'data-testid="paper-fee-notice"' in client.get(reverse("home")).content.decode()
    _rule(paper_fee.FROM_RULE, TODAY.isoformat(), RESOLUTION)
    assert 'data-testid="paper-fee-notice"' not in client.get(reverse("home")).content.decode()


def test_a_board_member_who_owns_a_home_sees_the_warning_without_dismiss(w):
    _fee(starts=TODAY + datetime.timedelta(days=60))
    member = make_member(board=True, lots=[LotFactory()])
    _profile(
        _person(member),
        electronic_notice_consent=False,
        consent_changed_at=timezone.now(),
        statement_every_month=True,
    )
    notice = paper_fee.dashboard_notice(member)
    assert notice is not None and notice["can_dismiss"] is False


# --- Asking for a paper statement every month (owner 2026-12-17) -------------------------


def _paper_owner_owing_nothing():
    lot = LotFactory(street_address="6 Example Lane\nAnytown, PA 19380")
    owner = make_member(lots=[lot])
    _profile(_person(owner), electronic_notice_consent=False, consent_changed_at=timezone.now())
    return lot, owner


def _letter_lots(groups):
    return {g["lot"].pk if hasattr(g["lot"], "pk") else g["lot"] for g in groups}


def test_an_owner_on_paper_can_ask_for_a_statement_every_month_and_pays_the_fee(w, client):
    _fee()
    lot, owner = _paper_owner_owing_nothing()
    period = paper_statements.current()
    assert lot.pk not in _letter_lots(paper_statements.recipients(period))  # owes nothing
    client.force_login(owner)
    page = client.get(reverse("my_profile")).content.decode()
    assert 'data-testid="statement-every"' in page
    assert 'data-testid="paper-fee-warning"' in page
    assert (
        "Mail me a statement every month, even when I owe nothing ($2.00 paper statement fee "
        "each)" in page
    )
    response = client.post(
        reverse("my_profile"), {"section": "statement_every", "statement_every_month": "on"}
    )
    assert response.status_code == 302
    assert _profile(_person(owner)).statement_every_month
    event = AuditEvent.objects.filter(action="profile.updated").latest("pk")
    assert event.metadata["statement_every_month"] is True
    assert lot.pk in _letter_lots(paper_statements.recipients(period))
    assert paper_statements.asked_lots({lot.pk, w["lots"][0].pk}) == {lot.pk}
    mailing = paper_statements.prepare(actor=w["board"])
    papermail.record_mailed(mailing, actor=w["manager"], mailed_on=TODAY)
    assert len(_fees(lot)) == 1
    # Turned off again: back to statements only when something is owed.
    client.post(reverse("my_profile"), {"section": "statement_every"})
    assert not _profile(_person(owner)).statement_every_month


def test_the_every_month_choice_is_only_for_owners_on_paper(w, client):
    _lot, owner = _paper_owner_owing_nothing()
    client.force_login(owner)
    page = client.get(reverse("my_profile")).content.decode()
    # No fee set: offered without a price or warning.
    assert "Mail me a statement every month, even when I owe nothing<" in page.replace(
        "</label>", "<"
    )
    assert 'data-testid="paper-fee-warning"' not in page
    client.force_login(w["emailed"])
    assert 'data-testid="statement-every"' not in client.get(reverse("my_profile")).content.decode()
    # The board already mails every paper home: nothing to ask for.
    _rule("statements.paper_every_home", "true")
    client.force_login(owner)
    assert 'data-testid="statement-every"' not in client.get(reverse("my_profile")).content.decode()
    # Someone who owns no home cannot set it.
    client.force_login(make_member())
    response = client.post(
        reverse("my_profile"), {"section": "statement_every", "statement_every_month": "on"}
    )
    assert response.status_code == 403


# --- 0.128.0 review fixes ----------------------------------------------------------------


def test_a_sale_before_the_mailing_never_charges_the_buyer(w):
    """BUG-001: the fee goes on the account the letter was printed for; a
    sale that closes it before the mailing is recorded charges nobody."""
    _fee()
    mailing = paper_statements.prepare(actor=w["board"])
    buyer = PersonFactory(display_name="Bea Buyer")
    community.transfer_lot(w["lots"][2], new_owners=[buyer], actor=SYSTEM)
    papermail.record_mailed(mailing, actor=w["manager"], mailed_on=TODAY)
    assert _fees(w["lots"][2]) == []
    assert not PaperMailFee.objects.unscoped("t").exists()


def test_while_the_board_mails_every_paper_home_nobody_pays_for_asking(w, client):
    """BUG-002: with statements.paper_every_home on, My profile hides the
    choice, so a choice made earlier neither charges nor warns."""
    _fee()
    _rule("statements.paper_every_home", "true")
    assert not paper_fee.choice_counts()
    mailing = paper_statements.prepare(actor=w["board"])
    papermail.record_mailed(mailing, actor=w["manager"], mailed_on=TODAY)
    assert not PaperMailFee.objects.unscoped("t").exists()
    _rule(paper_fee.FROM_RULE, (TODAY + datetime.timedelta(days=30)).isoformat(), RESOLUTION)
    assert paper_fee.dashboard_notice(w["post"]) is None


def test_a_letter_printed_before_the_first_day_is_never_charged(w):
    """CLM-001: a letter printed before the first day said when the fee
    starts, not that it added one, so mailing it later charges nothing."""
    _fee(starts=TODAY + datetime.timedelta(days=1))
    mailing = paper_statements.prepare(actor=w["board"])
    assert mailing.letter_date == TODAY
    # Recorded mailed on the first day: still nothing for this letter.
    assert paper_fee.on_mailed(mailing, TODAY + datetime.timedelta(days=1)) == 0
    assert not PaperMailFee.objects.unscoped("t").exists()


def test_a_piece_the_service_reported_failed_or_sandbox_is_never_charged(w):
    """BUG-003: only the pieces that went out count."""
    from comms.models import ProviderMailing, ProviderPiece, ProviderPieceEvent

    _fee()
    mailing = paper_statements.prepare(actor=w["board"])
    with system_access("t"):
        row = ProviderMailing.objects.create(mailing=mailing, sent_by=w["board"])
        pieces = []
        for i, _group in enumerate(mailing.groups):
            pieces.append(
                ProviderPiece.objects.create(
                    provider_mailing=row,
                    group=i,
                    lot_id=_group["lot"],
                    mailing_class="first_class",
                    idempotency_key=f"k{mailing.pk}-{i}",
                    order_id=f"o{mailing.pk}-{i}",
                )
            )
        ProviderPieceEvent.objects.create(piece=pieces[0], field="status", value="failed")
        if len(pieces) > 1:
            ProviderPieceEvent.objects.create(piece=pieces[1], field="sandbox", value="true")
            ProviderPieceEvent.objects.create(piece=pieces[-1], field="sandbox", value="false")
    went = paper_fee._sent_groups(mailing)
    assert 0 not in went
    if len(pieces) > 1:
        assert 1 not in went and len(pieces) - 1 in went


def test_a_fee_changed_after_printing_charges_what_the_letters_printed(w):
    """Aikido PR 208: the batch keeps the fee it was printed with; a later
    change to the amount, or a fee set after printing, never charges an
    amount the letters did not state."""
    _fee("200")
    printed = paper_statements.prepare(actor=w["board"])
    _rule(paper_fee.FEE_RULE, "500", RESOLUTION)
    papermail.record_mailed(printed, actor=w["manager"], mailed_on=TODAY)
    assert [e.amount_cents for e in _fees(w["lots"][2])] == [200]
    assert paper_fee.letter_words(printed)[0].endswith("$2.00 to your account.")


def test_a_batch_printed_before_any_fee_is_never_charged(w):
    printed = paper_statements.prepare(actor=w["board"])
    _fee()
    papermail.record_mailed(printed, actor=w["manager"], mailed_on=TODAY)
    assert not PaperMailFee.objects.unscoped("t").exists()
    assert paper_fee.letter_words(printed) == ()


def test_the_mailing_page_expects_the_fee_the_batch_was_printed_with(w):
    """Aikido PR 208: the expected charge on the batch's page reads the fee
    kept on the batch, not the rule as it stands later."""
    _fee("200")
    printed = paper_statements.prepare(actor=w["board"])
    _rule(paper_fee.FEE_RULE, "500", RESOLUTION)
    expected = paper_fee.expected_for(printed)
    assert expected["amount"] == "$2.00" and expected["letters"] == 1
    _rule(paper_fee.FEE_RULE, "0", RESOLUTION)
    assert paper_fee.expected_for(printed)["amount"] == "$2.00"


# --- Its own income account (D-FEES, 0.129.0) ----------------------------------------------


def test_the_fee_is_booked_to_its_own_income_account_and_budget_source(w):
    from comms.services import paper_fee_entry_ids
    from ledger import fee_schedule
    from ledger.accounting import journal_lines
    from ledger.books import statements
    from ledger.models import IncomeSource

    own = "4920 Paper statement fees"
    _fee()
    mailing = paper_statements.prepare(actor=w["board"])
    papermail.record_mailed(mailing, actor=w["manager"], mailed_on=TODAY)
    entry = _fees(w["lots"][2])[0]
    assert paper_fee_entry_ids() == {entry.pk}
    lines = journal_lines(TODAY - datetime.timedelta(days=1), TODAY)
    assert [(x.credit, x.debit) for x in lines if x.account == own] == [(200, 0)]
    # The other charges (the gate fobs) stay where they were.
    assert sum(x.credit for x in lines if x.account == "4910 Other owner charges") == 5 * 2500
    # A reversal follows the fee to its account.
    ledger.reverse_entry(entry, reason="Waived (test)", actor=w["board"])
    lines = journal_lines(TODAY - datetime.timedelta(days=1), TODAY)
    assert sorted((x.credit, x.debit) for x in lines if x.account == own) == [(0, 200), (200, 0)]
    assert statements.income_accounts()[IncomeSource.PAPER_FEES] == [own]
    assert own in statements.income_accounts()[IncomeSource.OTHER]
    row = next(f for f in fee_schedule.schedule() if f.key == "paper_fee")
    assert row.charged and row.amount == "$2.00" and row.account == own
    assert row.authority == RESOLUTION


def test_a_paper_fee_line_takes_the_fee_out_of_other_income_before_the_books(w):
    from ledger.models import IncomeSource

    _fee()
    mailing = paper_statements.prepare(actor=w["board"])
    papermail.record_mailed(mailing, actor=w["manager"], mailed_on=TODAY)

    def total(source, present):
        with system_access("t"):
            return sum(
                LedgerEntry.objects.filter(
                    ledger.income_entries(source, present), lot__in=w["lots"]
                ).values_list("amount_cents", flat=True)
            )

    assert total(IncomeSource.OTHER, {IncomeSource.OTHER}) == 5 * 2500 + 200
    present = {IncomeSource.OTHER, IncomeSource.PAPER_FEES}
    assert total(IncomeSource.OTHER, present) == 5 * 2500
    assert total(IncomeSource.PAPER_FEES, present) == 200


def test_the_schedule_says_why_no_fee_is_charged(w):
    from ledger import fee_schedule

    def row():
        return next(f for f in fee_schedule.schedule() if f.key == "paper_fee")

    assert not row().charged and "no paper statement fee" in row().why_not
    _fee()
    _rule("statements.paper_every_home", "true")
    assert not row().charged and "Every home gets a paper statement" in row().why_not


def test_the_account_move_does_nothing_while_no_month_is_closed(w):
    import importlib

    from django.apps import apps

    from ledger.books.models import GLMappingChange

    migration = importlib.import_module("ledger.migrations.0082_paper_fee_account")
    migration.keep_closed_months(apps, None)
    assert not GLMappingChange.objects.filter(key="paper_fee").exists()


def test_a_fee_starting_later_is_not_charged_on_the_schedule_yet(w):
    from ledger import fee_schedule

    _fee(starts=TODAY + datetime.timedelta(days=30))
    row = next(f for f in fee_schedule.schedule() if f.key == "paper_fee")
    assert not row.charged and row.why_not.startswith("It starts on")
    assert "Paper statement fee" not in fee_schedule.certificate_text()
