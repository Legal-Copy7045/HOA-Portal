"""Free-text citations, "the documents are silent" answers and dollar boxes
with thousands separators (owner 2026-12-13). Fictional data only."""

from pathlib import Path

import pytest
from django.urls import reverse

from community import services
from community.models import GoverningRule
from community.rule_input import to_stored, to_typed
from community.rules import (
    REGISTRY,
    SILENT_GATES,
    citation_kind,
    citation_problem,
    rule_with_citation,
    rules_needing_attention,
)
from community.tests.factories import LotFactory, make_member
from core.money import MoneyField, format_cents, parse_cents

pytestmark = pytest.mark.django_db

GATE = "insurance.req.documents"
AMOUNT = "insurance.req.gl_aggregate_cents"
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def board(client):
    user = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    client.force_login(user)
    return user


def _errors(response):
    form = (response.context or {}).get("rule_form")
    return dict(form.errors) if form is not None and form.errors else response.status_code


def _post_records(client, **typed):
    """Save the Renewals and records step as the browser does: every box,
    blank unless given (slug "." -> "-")."""
    from community import setup

    data = {"feature__renewals": "on", "feature__records_retention": "on"}
    for spec in setup.rules_for("records"):
        slug = spec.key.replace(".", "-")
        data[f"{slug}__value"] = ""
        data[f"{slug}__citation"] = ""
    for name, value in typed.items():
        data[name] = value
    return client.post(reverse("setup_step", args=["records"]), {"action": "save", **data})


# --- Citations are free text -------------------------------------------------------------


@pytest.mark.parametrize(
    "citation",
    ["2,000,000 aggregate: Lender", "per the treasurer", "Board resolution", "Declaration §6.3"],
)
def test_any_non_empty_text_is_a_citation(board, citation):
    assert citation_problem(AMOUNT, "200000000", citation) == ""
    services.set_rule(key=AMOUNT, value="200000000", citation=citation, actor=board)
    assert GoverningRule.objects.get(key=AMOUNT).citation == citation


def test_an_insurance_minimum_never_needs_a_citation(board):
    # Owner 2026-12-13: the minimums are optional and advisory; a source is
    # welcome but never asked for (it was until then when not silent).
    assert citation_problem(AMOUNT, "200000000", "   ") == ""


def test_the_wizard_saves_a_free_text_citation(client, board):
    response = _post_records(
        client,
        **{
            "insurance-req-gl_aggregate_cents__value": "2,000,000",
            "insurance-req-gl_aggregate_cents__citation": "2,000,000 aggregate: Lender",
        },
    )
    assert response.status_code == 302, _errors(response)
    row = GoverningRule.objects.filter(key=AMOUNT).first()
    assert row is not None and row.value == "200000000"
    assert row.citation == "2,000,000 aggregate: Lender"


def test_a_citation_is_escaped_on_the_page(client, board):
    services.set_rule(
        key=AMOUNT, value="100000000", citation="<script>x</script> Lender", actor=board
    )
    html = client.get(reverse("setup_step", args=["records"])).content.decode()
    assert "<script>x</script>" not in html


# --- "The documents are silent" ----------------------------------------------------------


def test_the_gate_is_registered():
    assert SILENT_GATES[GATE][0] == "none"
    assert REGISTRY[GATE].group == REGISTRY[AMOUNT].group


def test_silent_documents_make_the_amounts_the_boards_call(board):
    services.set_rule(key=GATE, value="none", actor=board)
    services.set_rule(key=AMOUNT, value="100000000", actor=board)  # no citation
    assert citation_kind(REGISTRY[AMOUNT]) == "board_call"
    assert citation_kind(REGISTRY[GATE]) == "board_call"
    assert AMOUNT not in {s.key for s in rules_needing_attention()}
    assert "Board's call" in rule_with_citation(AMOUNT)[1]
    assert citation_problem(AMOUNT, "100000000", "") == ""


def test_without_the_silent_answer_a_source_is_optional(board):
    services.set_rule(key=GATE, value="recorded", actor=board)
    assert citation_kind(REGISTRY[AMOUNT]) == "optional"
    assert citation_problem(AMOUNT, "100000000", "") == ""
    services.set_rule(key=AMOUNT, value="100000000", actor=board)
    assert AMOUNT not in {s.key for s in rules_needing_attention()}


def test_the_wizard_shows_the_boards_call_not_needs_a_citation(client, board):
    services.set_rule(key=GATE, value="none", actor=board)
    services.set_rule(key=AMOUNT, value="100000000", actor=board)
    html = client.get(reverse("setup_step", args=["records"])).content.decode()
    block = html.split(f'id="rule-{AMOUNT}"')[1].split('<div class="setup-rule"')[0]
    assert "Needs a value or citation" not in block
    assert 'data-testid="board-call"' in block


def test_the_wizard_saves_amounts_with_silent_documents_and_no_citation(client, board):
    response = _post_records(
        client,
        **{
            "insurance-req-documents__value": "none",
            "insurance-req-gl_aggregate_cents__value": "$1,000,000.00",
        },
    )
    assert response.status_code == 302, _errors(response)
    assert GoverningRule.objects.get(key=AMOUNT).value == "100000000"


# --- Dollars with separators --------------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "cents"),
    [("1,000,000", 100000000), ("$1,250.50", 125050), ("1250", 125000), ("$ 75.00", 7500)],
)
def test_the_server_accepts_commas_and_a_dollar_sign(typed, cents):
    assert parse_cents(typed) == cents
    assert to_stored(REGISTRY["late_fee.cents"], typed) == str(cents)


def test_money_shows_separators():
    spec = REGISTRY["late_fee.cents"]
    assert to_typed(spec, "100000000") == "1,000,000.00"
    assert format_cents(123456789) == "$1,234,567.89"


def test_money_widgets_carry_the_currency_marker():
    html = MoneyField().widget.render("amount", "", MoneyField().widget_attrs(MoneyField().widget))
    attrs = MoneyField().widget_attrs(MoneyField().widget)
    assert "data-currency" in attrs and attrs["inputmode"] == "decimal"
    assert html


def test_the_wizard_money_box_is_marked(client, board):
    html = client.get(reverse("setup_step", args=["charge"])).content.decode()
    assert "data-currency" in html


def test_the_script_is_loaded_without_inline_code():
    base = (ROOT / "templates/base.html").read_text()
    assert "js/currency.js" in base
    script = (ROOT / "static/js/currency.js").read_text()
    assert "addEventListener" in script and "eval(" not in script
    assert "innerHTML" not in script


def test_the_pdf_amount_has_separators():
    from core import pdf

    assert pdf.__file__
    source = (ROOT / "core/pdf.py").read_text()
    assert 'f"${cents // 100:,}.{cents % 100:02d}"' in source


def test_the_wizard_row_grid_aligns_controls():
    css = (ROOT / "static/css/site.css").read_text()
    assert "grid-template-rows: subgrid" in css


@pytest.mark.parametrize(
    "text",
    ["12 34", "1,2,3", "1,23", "12.345", "1e5", "(125.00)"],
    ids=["space", "ones", "short-group", "three-decimals", "exponent", "parens"],
)
def test_a_malformed_amount_is_refused_not_reread(text):
    """0.106.0 review BUG-006: commas only as thousands separators."""
    from core.money import parse_cents

    with pytest.raises(ValueError):
        parse_cents(text)


def test_a_silent_answer_lifts_a_documents_citation_outside_insurance(monkeypatch):
    """0.106.0 review BUG-009: ``silent`` is honored for any gated group, not
    only the insurance minimums (which never need one)."""
    import community.rules as rules

    key = "board.action_without_meeting"
    group = REGISTRY[key].group
    assert citation_problem(key, "majority", "")  # needs the Bylaws section
    monkeypatch.setitem(rules.SILENT_GATES, "test.silent_gate", ("none", group))
    assert citation_problem(key, "majority", "", silent=True) == ""
    assert citation_problem(key, "majority", "", silent=False)
    # None reads the recorded answer: none recorded, so the citation is still needed.
    assert citation_problem(key, "majority", "")
