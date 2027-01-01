"""0.67.0 walkthrough, money and paying: My account puts the amount due and
How to pay first and the statement newest first with the last three months
open (WD-HOME-002, WP-HOME-002); late interest and late fees read in plain
words with the posted calculation and citation under "Why?" (WP-HOME-003);
a former owner's My history has three labelled balances and explains later
entries in words without account numbers (WD-HOME-015, WP-HOME-024); no
phone number on those pages (owner 2026-12-03); Budget and money reads one
set of figures (WD-HOME-022)."""

from __future__ import annotations

import datetime
from types import SimpleNamespace

import pytest
from django.urls import reverse

from community.models import CommunityProfile
from core.scoping import system_access
from ledger import views as ledger_views
from ledger.models import EntryKind, LedgerEntry
from ledger.tests.test_accounting_scenarios import TODAY, _charge, _sell, ago, w  # noqa: F401

pytestmark = pytest.mark.django_db

INTEREST_TEXT = (
    "Interest on overdue assessments ($45.00 more than 30 days late), 10% a year "
    "(Declaration §6.6 (demo))"
)


def _entry(lot, kind, cents, on, description, period=""):
    with system_access("test"):
        return LedgerEntry.objects.create(
            lot=lot,
            kind=kind,
            amount_cents=cents,
            posted_on=on,
            description=description,
            period=period,
        )


def _page(client, user, name="my_account") -> str:
    client.force_login(user)
    response = client.get(reverse(name))
    assert response.status_code == 200
    return response.content.decode()


def _short(day):
    from core.dates import short_date

    return short_date(day)


def test_interest_and_late_fee_read_in_plain_words_with_why(client, w):  # noqa: F811
    dues_day = ago(70)
    _entry(w["lot"], EntryKind.ASSESSMENT, 4500, dues_day, "Dues (test)", period="2026-01")
    _entry(w["lot"], EntryKind.INTEREST, 38, ago(2), INTEREST_TEXT, period="2026-02")
    _entry(
        w["lot"],
        EntryKind.LATE_FEE,
        2500,
        ago(1),
        "Late fee January 2026 (Declaration §7.2 (QA))",
        period="2026-01",
    )
    html = _page(client, w["owner"])
    assert f"Late interest on the {_short(dues_day)} charge" in html
    assert f"Late fee on the {_short(dues_day)} charge" in html
    # The posted calculation and citation stay available behind "Why?".
    assert html.count('data-testid="why"') >= 2 and "Declaration §6.6 (demo)" in html
    assert '<summary class="small">Why?</summary>' in html
    # Another owner never sees them (cross-owner).
    other = _page(client, w["owner_b"])
    assert "Late interest on" not in other and "Declaration §6.6 (demo)" not in other


def test_plain_words_name_several_charges_and_fall_back():
    from ledger import owner_words

    days = [datetime.date(2026, 9, 1), datetime.date(2026, 10, 1)]
    assert owner_words._dates_text(days[:1]).startswith("the Sep 1")
    assert " and " in owner_words._dates_text(days) and "charges" in owner_words._dates_text(days)
    fee = SimpleNamespace(
        period="", description="Late fee - Pond dredging, installment 2 (Declaration §7.2)"
    )
    assert owner_words._late_fee_words(fee) == "Late fee - Pond dredging, installment 2"


def test_my_account_puts_how_to_pay_before_charges_and_statement(client, w):  # noqa: F811
    profile = CommunityProfile.get()
    profile.remit_to = "PO Box 12\nSomewhere, PA 17000"
    profile.save()
    _charge(w, 4500, "Dues (test)", ago(3))
    html = _page(client, w["owner"])
    due = html.index("amount-big")
    how = html.index('data-testid="how-to-pay"')
    charges = html.index("<h3>Open charges</h3>")
    statement = html.index("<h3>Statement</h3>")
    pdf = html.index(reverse("my_statement_pdf", args=[w["lot"].pk]))
    # Owner 2026-12-13: the statement downloads moved into the Statement section.
    assert due < how < charges < statement < pdf
    assert "PO Box 12" in html[how:charges]


def test_statement_is_newest_first_with_three_months_open(client, w):  # noqa: F811
    _charge(w, 1100, "Old pool key", ago(200))
    _charge(w, 2200, "New gate remote", ago(1))
    html = _page(client, w["owner"])
    recent = html.split('data-testid="statement-recent"', 1)[1].split("</table>", 1)[0]
    older = html.split('data-testid="statement-older"', 1)[1].split("</details>", 1)[0]
    assert "New gate remote" in recent and "Old pool key" not in recent
    assert "Show full year" in older and "Old pool key" in older


def test_statement_parts_split_at_three_months():
    rows = [
        SimpleNamespace(posted_on=None),
        SimpleNamespace(posted_on=datetime.date(2026, 8, 31)),
        SimpleNamespace(posted_on=datetime.date(2026, 10, 1)),
        SimpleNamespace(posted_on=datetime.date(2026, 12, 2)),
    ]
    parts = ledger_views._statement_parts(rows, today=datetime.date(2026, 12, 3))
    assert parts["recent_from"] == datetime.date(2026, 10, 1)
    assert [r.posted_on for r in parts["recent_rows"]] == [
        datetime.date(2026, 12, 2),
        datetime.date(2026, 10, 1),
    ]
    assert [r.posted_on for r in parts["older_rows"]] == [datetime.date(2026, 8, 31), None]
    jan = ledger_views._statement_parts(rows, today=datetime.date(2027, 1, 5))
    assert jan["recent_from"] == datetime.date(2026, 11, 1)


def test_former_owner_history_has_three_balances_and_later_entry_in_words(client, w):  # noqa: F811
    from community.models import Account

    _charge(w, 4500, "Dues (test)", ago(60))
    _sell(w, ago(20))
    with system_access("test"):
        seller = Account.objects.filter(lot=w["lot"]).order_by("opened_on", "id").first()
        LedgerEntry.objects.create(
            lot=w["lot"],
            account_id=seller.pk,
            kind=EntryKind.PAYMENT,
            amount_cents=-4500,
            posted_on=ago(5),
            description="Payment (check)",
        )
    profile = CommunityProfile.get()
    profile.letter_contact = "Example Management Co. (demo) at 555-0100"
    profile.save()
    html = _page(client, w["owner"], "my_history")
    part = html.split('data-testid="history-balances"', 1)[1].split("</dl>", 1)[0]
    assert "Balance at sale" in part and "$45.00" in part
    assert "Later changes" in part and "-$45.00" in part
    assert "Balance now" in part and "$0.00" in part
    lines = html.split('data-testid="later-lines"', 1)[1].split("</ul>", 1)[0]
    assert "$45.00 payment" in lines and "after the sale" in lines
    assert seller.number not in lines
    assert "Nothing is owed on this old account." in html
    assert "nothing from after your sale is shown" not in html
    assert "555-0100" not in html
    # Another owner never reads this history (cross-owner).
    client.force_login(w["owner_b"])
    assert client.get(reverse("my_history")).status_code in (403, 404)


def test_former_owner_dashboard_and_ask_board_have_no_phone_number(client, w):  # noqa: F811
    profile = CommunityProfile.get()
    profile.signin_help_contact = "the manager, 555-0100 (demo)"
    profile.letter_contact = "Example Management Co. (demo) at 555-0100"
    profile.remit_to = "PO Box 12\nSomewhere, PA 17000"
    profile.save()
    _sell(w, ago(20))
    home = _page(client, w["owner"], "home")
    assert "555-0100" not in home
    # Their login can't ask the board, so the address is there (WD-007).
    assert "PO Box 12" in home.split('data-testid="former-owner-contact"', 1)[1]
    assert reverse("ask_board") not in home
    ask = _page(client, w["owner"], "ask_board")
    assert "555-0100" not in ask and "PO Box 12" in ask.split('data-testid="former-mail-to"')[1]


def test_portal_statement_pdfs_name_ask_the_board_not_a_phone(w):  # noqa: F811
    from core.tests.pdftext import paragraph_text
    from ledger import letters

    profile = CommunityProfile.get()
    profile.letter_contact = "Example Management Co. (demo) at 555-0100"
    profile.save()
    paras, _due = letters.statement_paragraphs(w["lot"])
    text = " ".join(str(paragraph_text(p[1])) for p in paras)
    assert "555-0100" not in text and "Ask the board" in text
    # The copy printed to go by post keeps the board's contact line.
    mailed, _due = letters.statement_paragraphs(w["lot"], mailed=True)
    assert "555-0100" in " ".join(str(paragraph_text(p[1])) for p in mailed)


def test_chart_labels_fit_without_cutting_words():
    from ledger.charts import short_label

    assert short_label("Reserve contribution (to the reserve fund)") == "Reserve contribution"
    assert short_label("5100 Pond and stormwater") == "5100 Pond and stormwater"
    long = short_label("Landscaping and snow removal for every common area")
    assert long.endswith("…") and len(long) <= 30 and not long[:-1].endswith(" ")


def _row(label, actual, ytd, annual):
    return {
        "label": label,
        "actual": actual,
        "budget_ytd": ytd,
        "annual": annual,
        "over": False,
        "status": "On track for the time of year",
    }


def test_money_part_reads_the_budget_tables_figures_when_it_filled_months():
    """WD-HOME-022: the table filled Jan to Nov from the portal ledger; the
    surplus tile, "In plain words" and the bars used to read $0."""
    from ledger import insights

    progress = {
        "fiscal_year": 2026,
        "ledger_months": [datetime.date(2026, 1, 1)],
        "totals": {
            "income": {"actual": 2178000, "budget_ytd": 0, "annual": 2376000},
            "expense": {"actual": 85650, "budget_ytd": 0, "annual": 2330000},
            "reserve": {"actual": 0, "budget_ytd": 0, "annual": 46000},
        },
        "expense": [
            _row("Pond and stormwater", 85650, 550000, 600000),
            _row("Landscaping", 0, 825000, 900000),
        ],
        "reserve": [_row("Set aside for reserves", 0, 42167, 46000)],
    }
    ctx = {
        "fiscal_year": 2026,
        "past": False,
        "surplus": 0,
        "working": {"income": 0, "expense": 0, "result": 0},
        "spend": [_row("5100 Pond and stormwater", 0, 550000, 600000)],
        "spend_groups": [
            {"fund": "operating", "rows": [], "one_off": 0, "subtotal": {}},
            {"fund": "reserve", "rows": [], "one_off": 0, "subtotal": {}},
        ],
        "reserve_months": [],
        "collections": None,
        "sources": {"historic": False},
    }
    insights.align_with_progress(ctx, progress)
    assert ctx["surplus"] == 2178000 - 85650
    assert ctx["working"]["income"] == 2178000 and ctx["working"]["expense"] == 85650
    assert ctx["working"]["word"] == "Surplus"
    assert [r["actual"] for r in ctx["spend"]] == [85650, 0, 0]
    assert ctx["spend_groups"][0]["subtotal"]["actual"] == 85650
    # The reserve transfer is a chart bar, not an operating expense (BUG-003).
    labels = [r["label"] for r in ctx["spend_groups"][0]["rows"]]
    assert "Set aside for reserves" not in labels
    assert ctx["spend_groups"][0]["subtotal"]["annual"] == 600000 + 900000
    assert ctx["spend_groups"][1]["rows"] == []  # the reserve fund's own rows stay
    notes = " ".join(ctx["notes"])
    assert "0% of the budget" not in notes and "surplus of $20,923.50" in notes
    assert "Reserve contribution (to the res" not in str(ctx["chart_spend"])
    assert "$857" in str(ctx["chart_spend"]) or "$856" in str(ctx["chart_spend"])


def test_money_part_unchanged_without_filled_months():
    from ledger import insights

    ctx = {"fiscal_year": 2026, "surplus": 5, "spend": []}
    assert insights.align_with_progress(ctx, {"ledger_months": []})["surplus"] == 5
    assert insights.align_with_progress(ctx, None)["surplus"] == 5


def test_paying_help_says_also_only_beside_online_payment(monkeypatch):
    from community import help as helpdocs
    from payments import services as pay

    def text():
        return " ".join(p for s in helpdocs._paying() for p in s.paras)

    monkeypatch.setattr(pay, "checks_accepted", lambda request=None: True)
    monkeypatch.setattr(pay, "online_payments_enabled", lambda request=None: False)
    assert "Pay by check: How to pay on My account" in text() and "also pay" not in text()
    monkeypatch.setattr(pay, "online_payments_enabled", lambda request=None: True)
    assert "Paying by check? How to pay on My account" in text()


def test_interest_words_fall_back_when_the_grace_rule_changed_since_posting():
    """BUG-001 (0.67.0 review): a line posted under another grace period or
    fee rule never names charges by today's rule."""
    from ledger import owner_words

    d = datetime.date
    history = {
        "interest.grace_days": [(d(2026, 1, 5), "30"), (d(2026, 6, 1), "15")],
        "interest.include_fees": [],
    }
    assert not owner_words._rules_same_since(history, d(2026, 3, 1))
    assert owner_words._rules_same_since(history, d(2026, 7, 1))
    # A rule first recorded after the line was posted counts as unchanged.
    assert owner_words._rules_same_since(history, d(2025, 12, 1))
    line = SimpleNamespace(posted_on=d(2026, 3, 1))
    assert owner_words._interest_words(line, history) == owner_words.GENERIC_INTEREST


def test_only_the_newest_interest_lines_are_worked_out(monkeypatch):
    """BUG-002 (0.67.0 review): a long history does not replay the ledger for
    every interest line on each page view."""
    from ledger import owner_words

    calls = []
    monkeypatch.setattr(owner_words, "_rule_history", lambda: {})
    monkeypatch.setattr(owner_words, "_interest_words", lambda e, h=None: calls.append(e) or "x")
    lines = [
        SimpleNamespace(
            pk=i,
            kind=EntryKind.INTEREST,
            reverses_id=None,
            posted_on=datetime.date(2020, 1, 1) + datetime.timedelta(days=30 * i),
            description="d",
        )
        for i in range(60)
    ]
    words = owner_words.plain(lines)
    assert len(calls) == owner_words.MAX_DETAILED_INTEREST
    assert {e.pk for e in calls} == set(range(60 - owner_words.MAX_DETAILED_INTEREST, 60))
    assert words[0][0] == owner_words.GENERIC_INTEREST
