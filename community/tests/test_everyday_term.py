"""The everyday name for the monthly charge (D-EVERYDAY-TERM, owner
2026-12-18): the covenants' official title ("Common Facility Assessment")
stays in the books and on legal papers; owners read the board's everyday
name ("Dues") on pages, statements, emails, letters and Acorn's
balance answer. Posted history is never rewritten."""

import datetime

import pytest
from django.urls import reverse

from community import docread, services
from community.rules import REGISTRY, rules_needing_attention
from community.terms import charge_term, has_everyday_name, official_term
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import allocation, owner_words
from ledger import services as ledger
from ledger.models import EntryKind, LedgerEntry

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
TODAY = FIXED_DAY = datetime.date(2026, 6, 15)
DASH = "\N{EN DASH}"
OFFICIAL = "Common Facility Assessment"


def _official(value=OFFICIAL):
    services.set_rule(
        key="charge.term", value=value, citation="Declaration §8.1 (QA)", actor=SYSTEM
    )


def _everyday(value):
    services.set_rule(key="charge.everyday_term", value=value, citation="", actor=SYSTEM)


def _posted(lot, month):
    with system_access("t"):
        return LedgerEntry.objects.get(lot=lot, kind=EntryKind.ASSESSMENT, period=month)


@pytest.fixture
def home():
    services.set_rule(key="dues.monthly_cents", value="800", citation="Decl §8", actor=SYSTEM)
    lot = LotFactory()
    owner = make_member(lots=[lot])
    return lot, owner


def test_blank_everyday_name_uses_the_official_title_and_needs_nothing():
    _official()
    assert charge_term() == official_term()
    assert charge_term().singular == OFFICIAL
    assert not has_everyday_name()
    assert "charge.everyday_term" not in {s.key for s in rules_needing_attention()}
    assert REGISTRY["charge.everyday_term"].optional
    assert not REGISTRY["charge.everyday_term"].cited  # a plain-words choice, no citation


def test_the_everyday_name_is_what_people_read():
    _official()
    _everyday("Dues")
    assert charge_term().variants()["Term"] == "Dues"
    assert official_term().variants()["Term"] == OFFICIAL
    assert has_everyday_name()
    assert REGISTRY["dues.monthly_cents"].shown_label == "Monthly dues per home"


def test_the_everyday_name_takes_one_or_two_plain_words_only():
    with pytest.raises(services.CommunityError):
        _everyday("<script>")
    with pytest.raises(services.CommunityError):
        _everyday("x" * 80)
    with pytest.raises(services.CommunityError):
        _everyday("Monthly dues")  # pages already say "the monthly dues"
    _everyday("HOA fee")
    assert charge_term().variants()["term"] == "HOA fee"


def test_the_books_keep_the_official_title_and_owners_read_the_everyday_name(client, home):
    lot, owner = home
    _official()
    _everyday("Dues")
    ledger.post_monthly_assessments(year=TODAY.year, month=TODAY.month, actor=SYSTEM)
    entry = _posted(lot, f"{TODAY:%Y-%m}")
    assert entry.description == f"{OFFICIAL} {DASH} {TODAY:%B %Y}"  # the record
    assert allocation.charge_title(entry) == f"Dues {DASH} {TODAY:%B %Y}"
    assert allocation.charge_title(entry, official=True) == entry.description

    client.force_login(owner)
    page = client.get(reverse("my_account")).content.decode()
    assert f"Dues {DASH} {TODAY:%B %Y}" in page
    assert OFFICIAL not in page


def test_old_charges_show_the_new_name_without_changing_the_record(client, home):
    lot, owner = home
    _official()
    ledger.post_monthly_assessments(year=TODAY.year, month=TODAY.month, actor=SYSTEM)
    before = _posted(lot, f"{TODAY:%Y-%m}").description
    _everyday("Dues")
    entry = _posted(lot, f"{TODAY:%Y-%m}")
    assert entry.description == before  # append-only: never rewritten
    assert owner_words.everyday(entry) == f"Dues {DASH} {TODAY:%B %Y}"
    client.force_login(owner)
    assert f"Dues {DASH} {TODAY:%B %Y}" in client.get(reverse("my_account")).content.decode()


def test_a_prorated_line_keeps_its_note_in_the_everyday_name():
    _official()
    _everyday("Dues")
    entry = LedgerEntry(
        kind=EntryKind.ASSESSMENT,
        period="2026-06",
        description=f"{OFFICIAL} {DASH} June 2026 (Prorated: 10 of 30 days)",
    )
    assert owner_words.everyday(entry) == f"Dues {DASH} June 2026 (Prorated: 10 of 30 days)"


def test_a_board_typed_line_that_names_a_month_is_left_alone():
    _official()
    _everyday("Dues")
    text = f"Correction agreed with the owners at the annual meeting {DASH} June 2026"
    entry = LedgerEntry(kind=EntryKind.ASSESSMENT, period="2026-06", description=text)
    assert owner_words.everyday(entry) == text
    other = LedgerEntry(kind=EntryKind.OTHER_CHARGE, period="", description="Gate key replacement")
    assert owner_words.everyday(other) == "Gate key replacement"


def test_written_off_lines_read_in_the_everyday_name():
    _official()
    _everyday("Dues")
    entry = LedgerEntry(
        kind=EntryKind.WRITE_OFF, period="", description=f"Written off: {OFFICIAL} {DASH} June 2026"
    )
    assert owner_words.everyday(entry) == f"Written off: Dues {DASH} June 2026"


def test_upcoming_charges_and_acorns_balance_answer_use_the_everyday_name(home):
    lot, owner = home
    _official()
    _everyday("Dues")
    upcoming = ledger.upcoming_charges(0, lot_id=lot.pk)
    assert upcoming and upcoming[0].description.startswith(f"Dues {DASH} ")
    from community import assistant_mine

    with system_access("t"):
        answer = assistant_mine.answer("balance", owner)
    text = " ".join(line.text for line in answer.lines)
    assert "Dues" in text and OFFICIAL not in text


def test_legal_papers_keep_the_official_title(home):
    from ledger import letters

    _official()
    _everyday("Dues")
    second = letters.template("second")
    assert second.subject == f"DELINQUENT ASSOCIATION {OFFICIAL.upper()}S - SECOND NOTICE"
    assert "monthly common facility assessments" in letters.template("first").body
    assert "dues" not in letters.template("first").body.lower()


def test_the_statement_pdf_uses_the_everyday_name(home):
    from ledger import letters

    lot, _owner = home
    _official()
    _everyday("Dues")
    ledger.post_monthly_assessments(year=TODAY.year, month=TODAY.month, actor=SYSTEM)
    entry = _posted(lot, f"{TODAY:%Y-%m}")
    assert letters._activity_text(entry) == f"Dues {DASH} {TODAY:%B %Y}"


def test_the_documents_reader_never_proposes_the_everyday_name():
    keys = {c["key"] for c in docread.catalogue()}
    assert "charge.term" in keys
    assert "charge.everyday_term" not in keys


def test_the_settings_page_offers_both_names_and_saving_is_audited(client):
    board = make_member(board=True)
    client.force_login(board)
    page = client.get(reverse("community_settings")).content.decode()
    assert "Official name of the regular monthly charge" in page
    assert "Everyday name for the monthly charge" in page
    assert 'id="rule-charge.everyday_term"' in page
    assert 'placeholder="e.g. Dues or HOA fee"' in page
    from community.models import GoverningRule

    _everyday("Dues")
    assert GoverningRule.history.filter(key="charge.everyday_term", value="Dues").exists()


def test_an_owner_cannot_set_the_everyday_name(client, home):
    _lot, owner = home
    client.force_login(owner)
    response = client.post(
        reverse("community_settings"), {"key": "charge.everyday_term", "value": "Owner fee"}
    )
    assert response.status_code in (403, 404)
    assert charge_term().singular != "Owner fee"


def test_a_line_stored_under_an_earlier_official_title_reads_in_the_everyday_name():
    """Aikido early review (PR 229): a write-off stored under an older official
    title still reads in the everyday name after the title changes."""
    _official()
    _everyday("Dues")
    _official("Common Charge")
    entry = LedgerEntry(
        kind=EntryKind.WRITE_OFF, period="", description=f"Written off: {OFFICIAL} {DASH} June 2026"
    )
    assert owner_words.everyday(entry) == f"Written off: Dues {DASH} June 2026"
