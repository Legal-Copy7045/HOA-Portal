"""Citations only where a document sets the rule (A1-A3, B1, owner
2026-12-12): the board's own calls under its general powers need no
resolution and are never flagged; law-fixed settings cite the statute; the
Needs attention page lists every open setting from every step and saves them
at once through the same checks. Fictional data only."""

import pytest
from django.urls import reverse

from community import services
from community.rules import (
    BOARD_CALL_KEYS,
    LAW_CITATIONS,
    REGISTRY,
    citation_kind,
    rule_with_citation,
    rules_needing_attention,
)
from community.tests.factories import LotFactory, make_member

pytestmark = pytest.mark.django_db


def test_every_board_call_and_law_key_is_a_governing_setting():
    for key in BOARD_CALL_KEYS | set(LAW_CITATIONS):
        assert key in REGISTRY, key
        assert REGISTRY[key].cited, key


def test_a_resolution_the_documents_require_stays_required():
    # The Bylaws allow a late charge only by resolution; the resale fee is set
    # by resolution. Insurance minimums are advisory (owner 2026-12-13): a
    # source is optional.
    for key in ("late_fee.cents", "resale.fee_cents"):
        assert citation_kind(REGISTRY[key]) == "documents"
    assert citation_kind(REGISTRY["insurance.req.d_and_o"]) == "optional"


def test_a_board_call_value_without_citation_is_not_flagged():
    board = make_member(board=True)
    services.set_rule(key="collections.min_balance_cents", value="4000", actor=board)
    services.set_rule(key="vote.min_open_days", value="10", actor=board)
    needing = {s.key for s in rules_needing_attention()}
    assert "collections.min_balance_cents" not in needing
    assert "vote.min_open_days" in needing


def test_a_board_call_cites_the_general_powers():
    board = make_member(board=True)
    services.set_rule(key="collections.min_balance_cents", value="4000", actor=board)
    _value, cite = rule_with_citation("collections.min_balance_cents")
    assert cite == "Board's call under the board's general powers"
    services.set_rule(key="board.general_powers", value="Bylaws § 3.2", actor=board)
    _value, cite = rule_with_citation("collections.min_balance_cents")
    assert cite == "Board's call under the board's general powers (Bylaws § 3.2)"
    # A recorded citation still wins.
    services.set_rule(
        key="collections.min_balance_cents",
        value="4000",
        citation="Board resolution 2027-01-15",
        actor=board,
    )
    assert rule_with_citation("collections.min_balance_cents")[1] == "Board resolution 2027-01-15"


def test_a_clause_with_markup_shows_as_text_in_the_help(client):
    """Catch-up #441: the clause is typed by a person; the step's page escapes it, once."""
    board = make_member(board=True)
    services.set_rule(key="board.general_powers", value="Bylaws <b>3.2</b> & 4", actor=board)
    client.force_login(board)
    html = client.get(reverse("setup_step", args=["collections"])).content.decode()
    assert "Bylaws &lt;b&gt;3.2&lt;/b&gt; &amp; 4" in html
    assert "Bylaws <b>" not in html and "&amp;lt;" not in html


def test_law_fixed_settings_cite_the_statute():
    _value, cite = rule_with_citation("accounting.1099_threshold_cents")
    assert "26 U.S.C. § 6041" in cite
    assert "accounting.1099_threshold_cents" not in {s.key for s in rules_needing_attention()}


def test_the_wizard_marks_board_calls(client):
    board = make_member(board=True)
    client.force_login(board)
    html = client.get(reverse("setup_step", args=["collections"])).content.decode()
    assert 'data-testid="board-call"' in html
    assert "Optional: the board&#x27;s call under" in html


def test_needs_attention_page_lists_and_saves(client):
    board = make_member(board=True)
    client.force_login(board)
    page = client.get(reverse("setup_needs"))
    assert page.status_code == 200
    html = page.content.decode()
    assert 'data-testid="setup-needs"' in html
    assert 'id="rule-vote.min_open_days"' in html
    # The monthly assessment stays on its own page.
    assert 'id="rule-dues.monthly_cents"' not in html
    services.set_rule(key="vote.min_open_days", value="7", actor=board)
    from community.setup_views import _slug

    slug = _slug("vote.min_open_days")
    done = client.post(
        reverse("setup_needs"),
        {f"{slug}__value": "10", f"{slug}__citation": "Bylaws § 2.11(a)"},
    )
    assert done.status_code == 302
    _value, cite = rule_with_citation("vote.min_open_days")
    assert cite == "Bylaws § 2.11(a)"
    assert "vote.min_open_days" not in {s.key for s in rules_needing_attention()}


def test_needs_attention_page_is_board_only(client):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    assert client.get(reverse("setup_needs")).status_code in (403, 404)
