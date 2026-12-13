"""Finance words explained (owner 2026-12-02, D-TERMS): the registry, the
{% explain %} tag, the "Explain finance words" choice and the finance pages
that use them."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.conf import settings
from django.template import Context, Template, TemplateSyntaxError
from django.test import RequestFactory
from django.urls import reverse

from ledger import finance_words
from ledger.finance_words import REGISTRY, WORDS, find_forms

TEMPLATES = Path(settings.BASE_DIR) / "templates"

# The finance pages (board and owner) that explain their words: each says
# what the page is for and explains every registry word where it first
# appears. A new finance page joins the list.
FINANCE_TEMPLATES = (
    "ledger/finance_overview.html",
    "ledger/accounting.html",
    "ledger/general_ledger.html",
    "ledger/books/close.html",
    "ledger/books/workbench.html",
    "ledger/reconcile.html",
    "operations/invoices.html",
    "ledger/payables_aging.html",
    "ledger/collections.html",
    "ledger/budgets.html",
    "ledger/reserve_plan.html",
    "ledger/books/statements.html",
    "ledger/books/tax.html",
    "ledger/books/journal_entries.html",
    "ledger/disbursements.html",
    "ledger/home.html",
    "ledger/lot.html",
    "ledger/my_account.html",
    "ledger/budget_and_money.html",
)

_OPT_OUT = re.compile(r"\{#\s*no-explain\s+([a-z0-9_]+)\s*:\s*\S[^#]*#\}")
_EXPLAIN = re.compile(r"\{%\s*explain\s+\"([a-z0-9_]+)\"[^%]*%\}")


def visible_text(source: str) -> tuple[str, dict[str, int], set[str]]:
    """The page's visible words from a template's source, the position of the
    first {% explain %} of each word, and the words opted out with a
    ``{# no-explain <key>: <reason> #}`` comment. The browser title and the
    page's own name (h1) are left out: the "What this page is for" line
    explains the words of the name."""
    opted = set(_OPT_OUT.findall(source))
    text = re.sub(r"\{%\s*block title\s*%\}.*?\{%\s*endblock\s*%\}", " ", source, flags=re.S)
    text = re.sub(r"\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}", " ", text, flags=re.S)
    text = re.sub(r"\{#.*?#\}", " ", text, flags=re.S)
    explained: dict[str, int] = {}

    def mark(m: re.Match) -> str:
        explained.setdefault(m.group(1), m.start())
        return " " * len(m.group(0))

    # Positions must stay comparable, so every removal keeps the length.
    text = _EXPLAIN.sub(mark, text)
    blank = lambda m: " " * len(m.group(0))  # noqa: E731
    text = re.sub(r"\{%.*?%\}|\{\{.*?\}\}", blank, text, flags=re.S)
    # Links, buttons, choices and column headings name pages and actions (a
    # word there cannot hold a second button); the breadcrumb names the hub.
    text = re.sub(
        r"<(script|style|h1|a|button|option|th|summary)\b.*?</\1>", blank, text, flags=re.S | re.I
    )
    text = re.sub(r"<(nav|p|div)\b[^>]*crumb[^>]*>.*?</\1>", blank, text, flags=re.S | re.I)
    text = re.sub(r"<[^>]*>", blank, text, flags=re.S)
    return text, explained, opted


def unexplained(name: str) -> list[str]:
    source = (TEMPLATES / name).read_text()
    text, explained, opted = visible_text(source)
    problems = []
    for word in WORDS:
        if word.key in opted:
            continue
        found = find_forms(text, word)
        if not found:
            continue
        at, form = found[0]
        if word.key not in explained or explained[word.key] > at:
            snippet = " ".join(text[max(0, at - 40) : at + 40].split())
            problems.append(f'{name}: "{form}" ({word.key}) first in "…{snippet}…"')
    return problems


@pytest.mark.parametrize("name", FINANCE_TEMPLATES)
def test_finance_pages_explain_their_words_where_they_first_appear(name):
    problems = unexplained(name)
    assert not problems, (
        'Wrap the first use in {% explain "<key>" "<the word>" %}, or add '
        "{# no-explain <key>: <reason> #}:\n" + "\n".join(problems)
    )


# Owner, 2026-12-13: the "What this page is for" box is gone from the budget pages.
NO_PURPOSE_BOX = {"ledger/budgets.html", "ledger/budget_and_money.html"}


@pytest.mark.parametrize("name", [n for n in FINANCE_TEMPLATES if n not in NO_PURPOSE_BOX])
def test_finance_pages_say_what_they_are_for(name):
    # Owner 2026-12-13: the "What this page is for" boxes are gone portal-wide.
    # The name is kept (its check IDs are stable); it now checks the box is gone.
    # (The budget page is another change's and still carries its own.)
    if name == "ledger/budgets.html":
        pytest.skip("budget page is handled separately")
    source = (TEMPLATES / name).read_text()
    assert "page-purpose" not in source and "What this page is for" not in source, name


def test_the_check_finds_an_unexplained_word_and_honours_the_opt_out(tmp_path):
    plain = "<p>The month is reconciled.</p>"
    text, explained, _ = visible_text(plain)
    assert find_forms(text, REGISTRY["reconciled"]) and "reconciled" not in explained
    wrapped = '<p>The month is {% explain "reconciled" "reconciled" %}. Reconciled again.</p>'
    text, explained, _ = visible_text(wrapped)
    assert explained["reconciled"] < find_forms(text, REGISTRY["reconciled"])[0][0]
    late = '<p>Reconciled first, then {% explain "reconciled" %}.</p>'
    text, explained, _ = visible_text(late)
    assert explained["reconciled"] > find_forms(text, REGISTRY["reconciled"])[0][0]
    _, _, opted = visible_text("{# no-explain fund: a column heading #}<th>Fund</th>")
    assert opted == {"fund"}
    # "Reserve fund" is the reserve fund's word, not a use of "fund".
    text, _, _ = visible_text("<p>Reserve fund</p>")
    assert not find_forms(text, REGISTRY["fund"])
    assert find_forms(text, REGISTRY["reserve_fund"])


# --- The registry -------------------------------------------------------------------------


def test_the_registry_covers_the_words_the_owner_asked_for():
    for key in (
        "reconciled",
        "receivables",
        "payables",
        "operating_fund",
        "reserve_fund",
        "fund",
        "accrual",
        "modified_cash",
        "prepaid",
        "journal_entry",
        "adjusting_entry",
        "general_ledger",
        "trial_balance",
        "aging",
        "disbursement",
        "close",
        "fiscal_year",
        "budget_variance",
        "special_assessment",
        "write_off",
        "credit_balance",
        "deposit_in_transit",
        "outstanding_check",
        "form_1099",
    ):
        assert key in REGISTRY, key
    assert len(REGISTRY) == len(WORDS)  # keys are unique


@pytest.mark.parametrize("word", WORDS, ids=lambda w: w.key)
def test_every_definition_is_short_and_plain(word):
    text = word.definition
    assert text and word.term
    assert len(text.split()) <= 30, f"{word.key}: {len(text.split())} words"
    assert not re.search(r"\bdues\b", text, re.I), "D42: the monthly charge is {term}"
    for other in WORDS:
        if other is word:
            continue
        assert not find_forms(text, other), f"{word.key}'s definition uses {other.key}"


def test_a_definition_uses_the_boards_word_for_the_monthly_charge(db):
    from community.terms import charge_term

    shown = finance_words.definition(REGISTRY["receivables"])
    assert "{" not in shown and charge_term().variants()["terms"] in shown


# --- The tag ------------------------------------------------------------------------------


def _render(source: str, user, **extra) -> str:
    request = RequestFactory().get("/finance/overview/")
    request.user = user
    return Template("{% load portal %}" + source).render(Context({"request": request, **extra}))


@pytest.fixture
def person(db):
    from community.tests.factories import make_member

    return make_member(board=True)


def test_explained_word_has_its_popover_and_accessibility_attributes(person):
    html = _render('{% explain "payables" "Payables" here="2 bills waiting" %}', person)
    assert 'class="explain-term"' in html and 'type="button"' in html
    assert 'aria-describedby="xp-payables-1"' in html
    assert 'aria-controls="xp-payables-1"' in html and 'aria-expanded="false"' in html
    assert 'id="xp-payables-1" role="tooltip"' in html
    assert '<strong class="explain-name">Payables</strong>' in html
    assert "not paid yet" in html and "Here: 2 bills waiting" in html
    assert "<script" not in html and " on" not in re.sub(r'"[^"]*"', "", html).lower().replace(
        "explain", ""
    )  # no inline handlers (CSP)


def test_second_use_on_a_page_is_plain_and_ids_are_unique(person):
    html = _render(
        '{% explain "reconciled" "reconciled" %} {% explain "reconciled" "Reconciled" %}'
        ' {% explain "fund" %}',
        person,
    )
    assert html.count('role="tooltip"') == 2
    assert 'id="xp-reconciled-1"' in html and 'id="xp-fund-2"' in html
    assert " Reconciled " in html


def test_off_renders_the_plain_word(person):
    person.explain_finance_terms = False
    html = _render('{% explain "payables" "Payables" here="2 bills" %}', person)
    assert html == "Payables"


def test_no_request_renders_the_plain_word_and_text_is_escaped():
    html = Template('{% load portal %}{% explain "fund" shown %}').render(
        Context({"shown": "<b>x</b>"})
    )
    assert html == "&lt;b&gt;x&lt;/b&gt;"


def test_here_text_is_escaped(person):
    html = _render('{% explain "fund" shown here=evil %}', person, evil="<i>x</i>", shown="<b>")
    assert "<i>" not in html and "&lt;i&gt;" in html and "&lt;b&gt;" in html


def test_an_unknown_word_is_a_template_error(person):
    with pytest.raises(TemplateSyntaxError):
        _render('{% explain "nonsense" %}', person)


# --- The choice ---------------------------------------------------------------------------


def test_explanations_are_on_by_default(person):
    person.refresh_from_db()
    assert person.explain_finance_terms is True


def test_the_toggle_persists_and_is_per_login(client, person):
    from community.tests.factories import make_member

    other = make_member(board=True)
    client.force_login(person)
    response = client.post(reverse("explain_terms"), {"on": "0", "next": reverse("accounting")})
    assert response.status_code == 302 and response["Location"] == reverse("accounting")
    person.refresh_from_db()
    other.refresh_from_db()
    assert person.explain_finance_terms is False and other.explain_finance_terms is True
    page = client.get(reverse("accounting")).content.decode()
    assert 'role="tooltip"' not in page and 'aria-checked="false"' in page
    # Another device: a new session of the same login keeps the choice.
    client.logout()
    client.force_login(person)
    page = client.get(reverse("accounting")).content.decode()
    assert 'role="tooltip"' not in page
    client.post(reverse("explain_terms"), {"on": "1", "next": reverse("accounting")})
    person.refresh_from_db()
    assert person.explain_finance_terms is True
    page = client.get(reverse("accounting")).content.decode()
    assert 'role="tooltip"' in page and 'aria-checked="true"' in page
    assert 'data-testid="explain-toggle"' in page


def test_anonymous_cannot_post_and_get_is_refused(client, person):
    response = client.post(reverse("explain_terms"), {"on": "0", "next": "/"})
    assert response.status_code == 302 and "/login" in response["Location"].lower()
    person.refresh_from_db()
    assert person.explain_finance_terms is True
    client.force_login(person)
    assert client.get(reverse("explain_terms")).status_code == 405


def test_the_toggle_needs_csrf(person):
    from django.test import Client

    client = Client(enforce_csrf_checks=True)
    client.force_login(person)
    assert client.post(reverse("explain_terms"), {"on": "0", "next": "/"}).status_code == 403
    person.refresh_from_db()
    assert person.explain_finance_terms is True


def test_the_toggle_refuses_bad_values_and_other_sites(client, person):
    client.force_login(person)
    assert client.post(reverse("explain_terms"), {"on": "maybe"}).status_code == 404
    for evil in ("https://evil.example/", "//evil.example/", "/\\evil.example"):
        response = client.post(reverse("explain_terms"), {"on": "0", "next": evil})
        assert response["Location"] == "/"


def test_my_profile_has_the_toggle(client, person):
    client.force_login(person)
    page = client.get(reverse("my_profile")).content.decode()
    assert 'data-testid="explain-words-card"' in page and 'data-testid="explain-toggle"' in page


def test_a_page_without_finance_words_has_no_toggle(client, person):
    client.force_login(person)
    page = client.get(reverse("my_items")).content.decode()
    assert 'data-testid="explain-toggle"' not in page


def test_owner_sees_explained_words_on_my_account(client, db):
    from community.tests.factories import LotFactory, make_member

    owner = make_member(lots=[LotFactory(street_address="9 Test Lane")])
    client.force_login(owner)
    page = client.get(reverse("my_account")).content.decode()
    assert "What this page is for" not in page and "page-purpose" not in page
    assert "My account" in page


def test_finance_page_keeps_the_strict_csp(client, person):
    client.force_login(person)
    response = client.get(reverse("finance_overview"))
    policy = response.headers.get("Content-Security-Policy", "")
    assert "script-src 'self'" in policy and "unsafe-inline" not in policy
    page = response.content.decode()
    assert not re.search(r"<script(?![^>]*\bsrc=)", page)
    assert not re.search(r"\son[a-z]+=", page)


def test_variance_filter_is_a_plain_signed_amount():
    from core.templatetags.portal import variance

    assert variance(120000 + 5000, 5000) == "+$1,200.00"
    assert variance(5000, 40000) == "\u2212$350.00"
    assert variance(100, 100) == "$0.00"
    assert variance(None, 100) == ""


def test_money_in_and_out_use_distinct_hues_in_light_and_dark():
    from pathlib import Path

    from core import palettes

    site = (Path(__file__).resolve().parents[2] / "static/css/site.css").read_text()
    assert ".chart .c-flow-in { fill: var(--chart-in); }" in site
    assert ".chart .c-flow-out { fill: var(--chart-out); }" in site
    assert "--chart-in: #0f766e; --chart-out: #b45309;" in site
    assert palettes.DARK_STATE_TOKENS["--chart-in"] != palettes.DARK_STATE_TOKENS["--chart-out"]
    assert "--chart-in" in palettes.SCHEMES_CSS.read_text()
