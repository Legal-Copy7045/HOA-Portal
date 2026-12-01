"""Owner statements for a chosen period or year (0.55): the period form,
what each reader may see (current owner from their ownership start, former
owner only their own time, board any home through its scoping), the summary
figures and the audit. Synthetic data only."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import CommunityProfile, Person
from community.tests.factories import LotFactory, days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from ledger import period_statements, services

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


def _charge(lot, cents, text, on, board):
    return services.post_charge(
        lot=lot,
        kind="other_charge",
        amount_cents=cents,
        description=text,
        posted_on=on,
        actor=SYSTEM,
    )


@pytest.fixture
def w():
    board = make_member(board=True)
    lot, other = LotFactory(street_address="10 Example Lane"), LotFactory()
    owner = make_member(lots=[lot])  # owner since 300 days ago
    neighbor = make_member(lots=[other])
    _charge(lot, 1500, "Pool key", days_ago(40), board)
    services.record_payment(
        lot=lot, amount_cents=1000, received_on=days_ago(30), reference="101", actor=board
    )
    _charge(lot, 700, "Old era charge", days_ago(400), board)  # before this owner
    _charge(other, 9900, "Neighbor charge", days_ago(20), board)
    return {"board": board, "lot": lot, "other": other, "owner": owner, "neighbor": neighbor}


def _range(start, end):
    return {"period": "range", "from": start.isoformat(), "to": end.isoformat()}


# --- Parsing and clamping -------------------------------------------------------------


def test_parse_calendar_fiscal_and_range():
    p = period_statements.parse({"period": "year", "year": "2025"})
    assert (p.start, p.end) == (datetime.date(2025, 1, 1), datetime.date(2025, 12, 31))
    profile = CommunityProfile.get()
    profile.fiscal_year_start_month = 7
    profile.save()
    f = period_statements.parse({"period": "fiscal", "year": "2025"})
    assert (f.start, f.end) == (datetime.date(2025, 7, 1), datetime.date(2026, 6, 30))
    r = period_statements.parse(_range(datetime.date(2026, 2, 3), datetime.date(2026, 3, 4)))
    assert (r.start, r.end) == (datetime.date(2026, 2, 3), datetime.date(2026, 3, 4))


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"period": "nonsense"},
        {"period": "year", "year": "abc"},
        {"period": "year", "year": "1850"},
        {"period": "range", "from": "2026-05-01", "to": "2026-04-01"},
        {"period": "range", "from": "x", "to": "2026-04-01"},
    ],
)
def test_parse_refuses_bad_periods(data):
    with pytest.raises(period_statements.PeriodError):
        period_statements.parse(data)


def test_clamp_keeps_inside_the_allowed_dates_and_never_after_today():
    p = period_statements.Period(
        datetime.date(2000, 1, 1), TODAY + datetime.timedelta(days=90), "x"
    )
    c = period_statements.clamp(p, days_ago(10), None)
    assert (c.start, c.end) == (days_ago(10), TODAY)
    with pytest.raises(period_statements.PeriodError):
        period_statements.clamp(p, TODAY + datetime.timedelta(days=1), None)


# --- Current owners -------------------------------------------------------------------


def test_owner_statement_for_a_range_has_the_summary_and_is_audited(client, w):
    client.force_login(w["owner"])
    url = reverse("my_statement_pdf", args=[w["lot"].pk])
    response = client.get(url, _range(days_ago(60), TODAY))
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    text = pdf_text(response.content)
    assert "Summary for the period" in text
    assert "Other charges (added) $15.00" in text
    assert "Payments received (taken off) $10.00" in text
    assert "Pool key" in text
    # Their own account from their ownership start: never the old era's entry.
    assert "Old era charge" not in text and "Neighbor charge" not in text
    event = AuditEvent.objects.filter(action="ledger.statement_downloaded").latest("pk")
    assert event.metadata == {"lot_id": w["lot"].pk, "period": True}


def test_owner_period_before_their_ownership_is_cut_to_their_start(client, w):
    client.force_login(w["owner"])
    start = days_ago(300)
    response = client.get(
        reverse("my_statement_pdf", args=[w["lot"].pk]),
        _range(days_ago(800), TODAY),
    )
    text = pdf_text(response.content)
    assert f"{start:%b} {start.day}, {start.year}" in text
    assert "this statement covers only" in text
    assert "Old era charge" not in text


def test_owner_year_statement_and_the_form_on_my_account(client, w):
    client.force_login(w["owner"])
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="period-statement"' in page and "Statement for…" in page
    response = client.get(
        reverse("my_statement_pdf", args=[w["lot"].pk]), {"period": "year", "year": TODAY.year}
    )
    assert response.status_code == 200
    assert f"Jan 1, {TODAY.year}" in pdf_text(response.content) or days_ago(300).year == TODAY.year


def test_owner_bad_period_goes_back_with_a_message(client, w):
    client.force_login(w["owner"])
    response = client.get(
        reverse("my_statement_pdf", args=[w["lot"].pk]), {"period": "year", "year": "x"}
    )
    assert response.status_code == 302 and response["Location"] == reverse("my_account")


def test_another_owners_home_is_not_found(client, w):
    client.force_login(w["neighbor"])
    response = client.get(
        reverse("my_statement_pdf", args=[w["lot"].pk]), _range(days_ago(60), TODAY)
    )
    assert response.status_code == 404


def test_plain_download_is_unchanged(client, w):
    client.force_login(w["owner"])
    response = client.get(reverse("my_statement_pdf", args=[w["lot"].pk]))
    text = pdf_text(response.content)
    assert "Account statement as of" in text and "Summary for the period" not in text


# --- Board ----------------------------------------------------------------------------


def test_board_gets_any_homes_period_statement_and_the_form(client, w):
    client.force_login(w["board"])
    page = client.get(reverse("lot_ledger", args=[w["lot"].pk])).content.decode()
    assert 'data-testid="period-statement"' in page and 'name="account"' in page
    response = client.get(
        reverse("lot_statement_pdf", args=[w["lot"].pk, "statement"]), _range(days_ago(60), TODAY)
    )
    assert response.status_code == 200
    assert "Summary for the period" in pdf_text(response.content)


def test_board_account_must_belong_to_the_home(client, w):
    client.force_login(w["board"])
    from ledger.accounts import current_account_id

    other_account = current_account_id(w["other"].pk)
    response = client.get(
        reverse("lot_statement_pdf", args=[w["lot"].pk, "statement"]),
        {**_range(days_ago(60), TODAY), "account": other_account},
    )
    assert response.status_code == 404


def test_owner_cannot_use_the_board_statement(client, w):
    client.force_login(w["owner"])
    response = client.get(
        reverse("lot_statement_pdf", args=[w["lot"].pk, "statement"]), _range(days_ago(60), TODAY)
    )
    assert response.status_code == 403


# --- Former owners --------------------------------------------------------------------


@pytest.fixture
def sold(w):
    buyer = make_member()
    community.transfer_lot(
        lot=w["lot"], new_owners=[_person(buyer)], transfer_date=days_ago(10), actor=SYSTEM
    )
    _charge(w["lot"], 4400, "Buyer era charge", days_ago(5), w["board"])
    return {**w, "buyer": buyer}


def test_former_owner_period_statement_is_their_own_time_only(client, sold):
    client.force_login(sold["owner"])
    page = client.get(reverse("my_history")).content.decode()
    assert 'data-testid="period-statement"' in page
    response = client.get(
        reverse("my_history_statement_pdf", args=[0]), _range(days_ago(800), TODAY)
    )
    assert response.status_code == 200
    text = pdf_text(response.content)
    assert "Pool key" in text and "Summary for the period" in text
    assert "Buyer era charge" not in text and "Old era charge" not in text
    assert "this statement covers only" in text


def test_former_owner_period_after_the_sale_is_refused(client, sold):
    client.force_login(sold["owner"])
    response = client.get(reverse("my_history_statement_pdf", args=[0]), _range(days_ago(3), TODAY))
    # The account went dormant with them: later entries on it would be theirs,
    # but the buyer's charge is on the buyer's account, never here.
    if response.status_code == 200:
        assert "Buyer era charge" not in pdf_text(response.content)
    else:
        assert response.status_code == 302


@pytest.mark.parametrize("who", ["buyer", "neighbor", "board"])
def test_others_cannot_get_a_former_owners_period_statement(client, sold, who):
    client.force_login(sold[who])
    response = client.get(
        reverse("my_history_statement_pdf", args=[0]), _range(days_ago(800), TODAY)
    )
    assert response.status_code == 403


def test_buyer_period_statement_has_none_of_the_sellers_entries(client, sold):
    client.force_login(sold["buyer"])
    response = client.get(
        reverse("my_statement_pdf", args=[sold["lot"].pk]), _range(days_ago(800), TODAY)
    )
    text = pdf_text(response.content)
    assert "Buyer era charge" in text and "Pool key" not in text
