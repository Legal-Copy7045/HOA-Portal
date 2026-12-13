"""Persona walks for 0.91.0 (D205): the declarations page's own fields and
coverage lines on a policy, and the Declaration's insurance requirements
checked against the policies in force.

The manager records a package policy with its coverage lines through the
real Record a policy page; each board member sees, in My items, an info
line for a policy below a minimum the board noted (advisory since the
owner's 2026-12-13 simplification) (the manager records but never decides, so not);
the auditor reads the policy and its requirements and records nothing; an
owner and a visitor reach nothing. Every scenario runs in the shared persona
world's savepoint and asserts what changed, and that a refusal changed
nothing. All data is fictional."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

FUNCTION = "board.insurance_fields_091"
CARRIER = "Imaginary Casualty Company (persona)"


def _form(**over) -> dict:
    today = timezone.localdate()
    data = {
        "kind": "package",
        "carrier": CARRIER,
        "coverage_cents": "1,000,000",
        "starts_on": (today - datetime.timedelta(days=30)).isoformat(),
        "ends_on": (today + datetime.timedelta(days=335)).isoformat(),
        "named_insured": "Persona Creek Association (persona)",
        "agency_name": "Pretend Agency LLC (persona)",
        "terrorism": "excluded",
        "parts-TOTAL_FORMS": "1",
        "parts-INITIAL_FORMS": "0",
        "parts-0-name": "Commercial General Liability",
        "parts-0-premium_cents": "1,800",
        "lines-TOTAL_FORMS": "2",
        "lines-INITIAL_FORMS": "0",
        "lines-0-kind": "gl_occurrence",
        "lines-0-limit_cents": "1,000,000",
        "lines-0-limit_basis": "occurrence",
        "lines-1-kind": "gl_aggregate",
        "lines-1-limit_cents": "2,000,000",
        "lines-1-limit_basis": "aggregate",
    }
    data.update(over)
    return data


def _policies():
    from documents.models import InsurancePolicy

    return list(InsurancePolicy.objects.filter(carrier=CARRIER))


@pytest.fixture
def requirement(world):
    """Scene: the board entered the Declaration's aggregate requirement
    ($3,000,000, cited) during setup."""
    from community import services as community

    community.set_rule(
        key="insurance.req.gl_aggregate_cents",
        value="300000000",
        citation="Declaration §11.2 (persona)",
        actor=world.user("president"),
    )


@pytest.mark.scenario(FUNCTION, persona="manager")
def test_the_manager_records_a_package_with_its_lines(world, as_, effects, requirement):
    effects.mark()
    response = as_("manager").post(reverse("renewal_policy_new"), _form())
    assert response.status_code == 302
    (policy,) = _policies()
    assert policy.kind == "package" and policy.terrorism == "excluded"
    assert [x.kind for x in policy.coverage_lines.all()] == ["gl_occurrence", "gl_aggregate"]
    assert {e.action for e in effects.audit()} >= {
        "renewals.policy_recorded",
        "renewals.coverage_saved",
    }
    page = as_("manager").get(reverse("renewal_policy", args=[policy.pk])).content.decode()
    assert 'data-testid="requirement-insurance.req.gl_aggregate_cents"' in page
    # Advisory wording (owner 2026-12-13), never "Not met".
    assert "Below the minimum you noted" in page and "Declaration §11.2 (persona)" in page
    assert "Not met" not in page
    # The manager records; deciding is the board's: no item for the manager.
    from core.my_items import items_for

    assert not [i for i in items_for(world.user("manager")) if "minimum you noted" in i.title]


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", P.BOARD)
def test_each_board_member_sees_the_gap_in_my_items(world, as_, requirement, who):
    from core.my_items import items_for

    as_("manager").post(reverse("renewal_policy_new"), _form())
    mine = [i for i in items_for(world.user(who)) if "minimum you noted" in i.title]
    [item] = [i for i in mine if "General liability aggregate" in i.title]
    # Advisory (owner 2026-12-13): an info line, never a danger item, and the
    # Act's own lines stay on the Renewals page, not in My items.
    assert item.tone == "info"
    assert not any("Property insurance" in i.title for i in mine)
    page = as_(who).get(reverse("my_items")).content.decode()
    assert "Below the minimum you noted" in page


@pytest.mark.scenario(FUNCTION, persona="auditor")
def test_the_auditor_reads_and_records_nothing(world, as_, effects, requirement):
    as_("manager").post(reverse("renewal_policy_new"), _form())
    (policy,) = _policies()
    client = as_("auditor")
    page = client.get(reverse("renewal_policy", args=[policy.pk]))
    assert page.status_code == 200
    assert 'data-testid="policy-coverage"' in page.content.decode()
    effects.mark()
    assert client.post(reverse("renewal_policy", args=[policy.pk]), _form()).status_code == 403
    assert client.post(reverse("renewal_policy_new"), _form()).status_code == 403
    assert len(_policies()) == 1 and effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["sole_owner", "anonymous"])
def test_owners_and_visitors_reach_no_policy(world, as_, effects, who):
    as_("manager").post(reverse("renewal_policy_new"), _form())
    (policy,) = _policies()
    client = as_(who)
    effects.mark()
    for url in (reverse("renewals"), reverse("renewal_policy", args=[policy.pk])):
        response = client.get(url)
        if who == "anonymous":
            assert response.status_code == 302 and "login" in response["Location"]
        else:
            assert response.status_code in (403, 404)
    response = client.post(reverse("renewal_policy", args=[policy.pk]), _form(carrier="X"))
    assert response.status_code in (302, 403, 404)
    policy.refresh_from_db()
    assert policy.carrier == CARRIER and effects.nothing_changed(), effects.changes()
