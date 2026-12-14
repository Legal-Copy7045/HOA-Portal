"""Insurance made simple (owner 2026-12-13: "way too confusing"; the intent
was to upload the declarations page and see what is covered, never to
restrict anything).

* The setup wizard's "Insurance requirements" group is optional and
  advisory: nothing there needs attention or blocks a step while blank,
  and a minimum needs no citation.
* A policy below a minimum the board noted reads "Below the minimum you
  noted" in an info tone; no danger item anywhere; the § 5312(c) lapse
  notice stays (the statute's own duty).
* The Act's lines are one collapsed "What the law says" disclosure.
* Recording a policy starts with "Upload the declarations page"; a reading
  and a recorded policy show a plain "what's covered" summary.

Fictional data only: every policy, company and amount below is made up.
"""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse

from community import services as community
from community.models import Role
from community.rules import REGISTRY, citation_kind, rules_needing_attention
from community.tests.factories import make_member
from documents import insurance, renewals
from documents.models import InsurancePolicy

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]

TODAY = datetime.date(2026, 6, 15)  # the fixed_day fixture's day
CARRIER = "Imaginary Mutual (test)"
GROUP_KEYS = [k for k, s in REGISTRY.items() if s.group == "Insurance requirements"]


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture
def manager():
    return make_member(roles=[Role.MANAGER])


def _policy(board, **over):
    fields = {
        "kind": "package",
        "carrier": CARRIER,
        "policy_number": "SIM-0001",
        "coverage_cents": 100_000_000,
        "premium_cents": 420_000,
        "starts_on": TODAY - datetime.timedelta(days=30),
        "ends_on": TODAY + datetime.timedelta(days=335),
    }
    fields.update(over)
    return renewals.record_policy(
        actor=board,
        parts=[],
        lines=[
            {"kind": "gl_occurrence", "limit_cents": 100_000_000, "limit_basis": "occurrence"},
            {"kind": "gl_aggregate", "limit_cents": 200_000_000, "limit_basis": "aggregate"},
            {
                "kind": "property_blanket",
                "limit_cents": 75_000_000,
                "deductible_cents": 500_000,
            },
        ],
        **fields,
    )


# --- The setup wizard ----------------------------------------------------------------------


def test_no_insurance_setting_needs_attention_while_blank():
    needing = {s.key for s in rules_needing_attention()}
    assert GROUP_KEYS and not needing & set(GROUP_KEYS)
    for key in GROUP_KEYS:
        assert REGISTRY[key].optional, key


def test_a_minimum_without_a_citation_needs_no_attention(board):
    community.set_rule(key="insurance.req.documents", value="recorded", actor=board)
    community.set_rule(key="insurance.req.gl_aggregate_cents", value="300000000", actor=board)
    assert citation_kind(REGISTRY["insurance.req.gl_aggregate_cents"]) == "optional"
    assert not {s.key for s in rules_needing_attention()} & set(GROUP_KEYS)


def test_the_wizard_shows_no_warning_badge_for_empty_minimums(client, board):
    client.force_login(board)
    html = client.get(reverse("setup_step", args=["records"])).content.decode()
    for key in GROUP_KEYS:
        block = html.split(f'id="rule-{key}"')[1].split('<div class="setup-rule"')[0]
        assert "Needs a value" not in block, key
    assert "nothing is blocked" in html
    assert "compares them with the policies on file" in html


def test_the_wizard_saves_a_minimum_with_no_source(client):
    from community import setup
    from community.models import GoverningRule
    from community.tests.factories import LotFactory

    client.force_login(make_member(board=True, lots=[LotFactory(street_address="2 Beta Way")]))
    data = {"feature__renewals": "on", "feature__records_retention": "on", "action": "save"}
    for spec in setup.rules_for("records"):
        slug = spec.key.replace(".", "-")
        data[f"{slug}__value"] = ""
        data[f"{slug}__citation"] = ""
    data["insurance-req-documents__value"] = "recorded"
    data["insurance-req-gl_aggregate_cents__value"] = "3,000,000"
    response = client.post(reverse("setup_step", args=["records"]), data)
    assert response.status_code == 302
    row = GoverningRule.objects.get(key="insurance.req.gl_aggregate_cents")
    assert (row.value, row.citation) == ("300000000", "")


# --- Advisory wording and tone -------------------------------------------------------------


def test_below_a_noted_minimum_is_advisory_everywhere(client, board):
    from core.my_items import items_for

    _policy(board)
    community.set_rule(key="insurance.req.gl_aggregate_cents", value="300000000", actor=board)
    chk = insurance.check(TODAY)
    [req] = chk.below
    assert (req.status_label, req.tone) == ("Below the minimum you noted", "info")
    items = [i for i in items_for(board) if i.area == "Renewals"]
    assert [i.tone for i in items] == ["info"]
    assert items[0].title == "Below the minimum you noted: General liability aggregate"
    client.force_login(board)
    page = client.get(reverse("renewals")).content.decode()
    card = page.split('data-testid="insurance-requirements"')[1].split("</section>")[0]
    assert "Below the minimum you noted" in card and "Advisory only" in card
    assert "Not met" not in card and "tone-danger" not in card and "alert danger" not in card


def test_the_act_is_one_collapsed_disclosure(client, board):
    _policy(board)
    client.force_login(board)
    page = client.get(reverse("renewals")).content.decode()
    card = page.split('data-testid="insurance-requirements"')[1].split("</section>")[0]
    law = card.split('<details data-testid="insurance-law">')[1].split("</details>")[0]
    assert "<summary>What the law says (68 Pa.C.S. § 5312)</summary>" in law
    assert 'data-testid="requirement-act.a1"' in law and 'data-testid="insurance-info"' in law
    # Nothing of the Act is outside the disclosure.
    assert card.count("requirement-act.") == law.count("requirement-act.")


def test_a_lapse_still_asks_for_the_owners_notice(client, board):
    from core.my_items import items_for

    renewals.record_policy(
        actor=board,
        kind="property",
        carrier=CARRIER,
        coverage_cents=50_000_000,
        starts_on=TODAY - datetime.timedelta(days=366),
        ends_on=TODAY - datetime.timedelta(days=1),
    )
    [item] = [i for i in items_for(board) if i.title == "Notify all owners (§ 5312(c))"]
    assert item.tone == "warning"
    client.force_login(board)
    page = client.get(reverse("renewals")).content.decode()
    assert 'data-testid="insurance-lapsed"' in page and "§ 5312(c)" in page
    # The insurance items are never danger (the expired policy's own renewal
    # reminder is a separate, older item).
    assert not [
        i
        for i in items_for(board)
        if i.tone == "danger" and ("5312" in i.title or "minimum" in i.title)
    ]


# --- Upload first, and the summary card ----------------------------------------------------


def test_record_a_policy_starts_with_the_upload(client, board):
    client.force_login(board)
    page = client.get(reverse("renewal_policy_new")).content.decode()
    upload = page.index('data-testid="declarations-upload"')
    assert upload < page.index('name="carrier"')
    # The short form is visible; the other details are collapsed.
    more = page.index('data-testid="policy-more-details"')
    assert page.index('name="carrier"') < more < page.index('name="named_insured"')
    assert page.index('name="starts_on"') < more
    renewals_page = client.get(reverse("renewals")).content.decode()
    assert "Add a policy: upload its declarations page" in renewals_page


def test_the_policy_page_shows_whats_covered_first(client, board):
    p = _policy(board)
    client.force_login(board)
    page = client.get(reverse("renewal_policy", args=[p.pk])).content.decode()
    card = page.split('data-testid="coverage-summary"')[1].split("</section>")[0]
    assert CARRIER in card and "Jun 15, 2026" not in card
    assert "Policy period: May 16, 2026 \u2013 May 16, 2027" in card
    assert "total premium $4,200.00" in card
    assert "General liability: each occurrence: $1,000,000.00 per occurrence" in card
    assert "deductible $5,000.00" in card
    assert page.index('data-testid="coverage-summary"') < page.index('data-testid="policy-details"')
    assert page.index('data-testid="policy-all-details"') < page.index(
        'data-testid="policy-details"'
    )
    # No stored declarations page: no link.
    assert 'data-testid="summary-file"' not in card


def test_the_summary_links_the_stored_declarations_page(client, board):
    from documents.tests.helpers import pdf

    p = _policy(board, file=pdf("dec-page.pdf"))
    assert p.document_id
    client.force_login(board)
    page = client.get(reverse("renewal_policy", args=[p.pk])).content.decode()
    card = page.split('data-testid="coverage-summary"')[1].split("</section>")[0]
    assert 'data-testid="summary-file"' in card
    assert reverse("document_detail", args=[p.document_id]) in card


def test_a_policy_without_lines_summarizes_its_main_limit(board):
    p = renewals.record_policy(
        actor=board,
        kind="fidelity",
        carrier=CARRIER,
        coverage_cents=25_000_000,
        deductible_cents=100_000,
        starts_on=TODAY,
        ends_on=TODAY + datetime.timedelta(days=365),
    )
    s = insurance.summary_for_policy(p)
    assert s.lines == ["Fidelity bond / crime: $250,000.00 · deductible $1,000.00"]


def test_a_reading_is_summarized_above_the_form(client, board):
    from operations.declarations_models import DeclarationsReading

    reading = DeclarationsReading.objects.create(
        state="read",
        created_by=board,
        proposal={
            "carrier": CARRIER,
            "policy_number": "SIM-0002",
            "policy_type": "package",
            "starts_on": "2026-07-01",
            "ends_on": "2027-07-01",
            "premium_cents": 380_000,
            "coverages": [],
            "lines": [
                {"kind": "gl_occurrence", "name": "", "limit_cents": 100_000_000},
                {
                    "kind": "property_blanket",
                    "name": "Blanket building",
                    "limit_cents": 60_000_000,
                    "deductible_cents": 250_000,
                },
            ],
            "unclear": [],
        },
    )
    client.force_login(board)
    page = client.get(f"{reverse('renewal_policy_new')}?reading={reading.pk}").content.decode()
    card = page.split('data-testid="coverage-summary"')[1].split("</section>")[0]
    assert "What the declarations page says" in card and "Read by AI" in card
    assert CARRIER in card and "Policy period: Jul 1, 2026 \u2013 Jul 1, 2027" in card
    assert "total premium $3,800.00" in card
    assert "General liability: each occurrence: $1,000,000.00" in card
    assert "Blanket building: $600,000.00 · deductible $2,500.00" in card
    # Someone else's reading is a 404 (unchanged authorization).
    other = make_member(board=True)
    client.force_login(other)
    assert client.get(f"{reverse('renewal_policy_new')}?reading={reading.pk}").status_code == 404


def test_ai_off_says_the_file_is_kept_and_the_form_is_by_hand(client, board, monkeypatch):
    from core import ai

    monkeypatch.setattr(ai, "api_key", lambda: "")
    client.force_login(board)
    page = client.get(reverse("renewal_policy_new")).content.decode()
    assert "the page is still kept with the policy" in page
    assert "fill in the short form below by hand" in page


def test_who_may_record_is_unchanged(client, board, manager):
    owner = make_member()
    client.force_login(owner)
    assert client.get(reverse("renewal_policy_new")).status_code in (403, 404)
    p = _policy(board)
    assert client.get(reverse("renewal_policy", args=[p.pk])).status_code in (403, 404)
    client.force_login(manager)
    assert client.get(reverse("renewal_policy_new")).status_code == 200
    assert InsurancePolicy.objects.count() == 1


def test_only_not_required_answers_say_nothing_is_required(client, board):
    """0.106.0 review BUG-010: answers of only "Not required" leave no
    minimum to compare, so the card says so instead of "Advisory only"
    over an empty list."""
    _policy(board)
    community.set_rule(key="insurance.req.d_and_o", value="not_required", actor=board)
    chk = insurance.check(TODAY)
    assert not chk.silent and chk.recorded == []
    client.force_login(board)
    page = client.get(reverse("renewals")).content.decode()
    card = page.split('data-testid="insurance-requirements"')[1].split("</section>")[0]
    assert 'data-testid="insurance-silent"' in card and "Advisory only" not in card
