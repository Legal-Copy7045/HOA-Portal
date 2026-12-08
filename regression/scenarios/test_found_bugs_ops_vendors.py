"""FOUND-BUG group (B084, area ops/vendors): code-list rules the board cannot save.

The governing rules ``tax.1099_misc_categories`` (expense category codes reported
on Form 1099-MISC instead of 1099-NEC) and ``tax.nonqualifying_accounts`` (account
codes left out of Form 1120-H exempt-function income) hold lists of codes such as
``5100`` or ``6400 6900``. ``community.rules.validate_value`` applies the charge
name check ("one or two plain words, letters only", ``community.terms.VALID``) to
every free-text rule without choices, so neither can be saved with a code, not
even the shipped default ``6400 6900``. The office duty texts
(``office.*_duties``) are refused the same way.

Not fixed here: the fix loosens what the board may enter for governing rules, so
it is the owner's call (HANDBACK_area_ops_vendors.md). Each scenario is a strict
expected failure: it turns red the day the rule can be saved, as a reminder to
make it a plain scenario.
"""

import pytest
from django.urls import reverse

pytestmark = [pytest.mark.django_db, pytest.mark.found_bug("code-list rules refused")]

FOUND = (
    "FOUND (B084): validate_value applies the charge-name check to every free-text rule, "
    "so a code list cannot be saved"
)


def _rule(key):
    from community.rules import rule

    return rule(key)


@pytest.mark.xfail(strict=True, reason=FOUND)
@pytest.mark.scenario("vendors.1099_list", persona="treasurer")
def test_the_treasurer_saves_an_expense_category_for_form_1099_misc(world, as_, effects):
    effects.mark()
    response = as_("treasurer").post(
        reverse("community_rule_save"),
        {
            "key": "tax.1099_misc_categories",
            "value": "5100",
            "citation": "IRS instructions for Forms 1099-MISC (fictional citation)",
        },
    )
    assert response.status_code == 302
    assert _rule("tax.1099_misc_categories") == "5100"
    assert effects.audit(), "saving a governing rule is audited"


@pytest.mark.xfail(strict=True, reason=FOUND)
@pytest.mark.scenario("vendors.1099_list", persona="treasurer")
def test_the_treasurer_saves_the_shipped_nonqualifying_accounts_list_again(world, as_, effects):
    effects.mark()
    as_("treasurer").post(
        reverse("community_rule_save"),
        {
            "key": "tax.nonqualifying_accounts",
            "value": "6400 6900",
            "citation": "IRC section 528 (fictional citation)",
        },
    )
    from community.models import GoverningRule
    from core.scoping import system_access

    with system_access("persona rule"):
        saved = GoverningRule.objects.filter(key="tax.nonqualifying_accounts").exists()
    assert saved
