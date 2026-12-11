"""The portal's § 5312 wording against the official text (owner supplied
2026-12-11, docs/reference/pa-68-5312.txt): every check, help text and the
§ 5312(c) letter says what the Act says, and no more."""

from __future__ import annotations

import datetime
from pathlib import Path

from community import pa_law
from community.rules import REGISTRY
from documents import insurance
from documents.renewal_views import PolicyForm

REFERENCE = Path(__file__).resolve().parents[2] / "docs" / "reference" / "pa-68-5312.txt"


def _statute() -> str:
    return " ".join(REFERENCE.read_text(encoding="utf-8").split())


def test_the_official_text_is_kept_with_its_source_and_amendment():
    text = _statute()
    assert text.startswith("68 Pa.C.S. § 5312")
    assert "Source:" in text and "Act 189 of 2004" in text
    assert "(Nov. 30, 2004, P.L.1486, No.189, eff. 60 days)" in text
    assert "Act 189 amended subsecs. (a), (c), (f) and (h) and added subsec. (j)." in text
    for sub in "abcdefghij":
        assert f"({sub}) " in text


def test_the_phrases_the_checks_rely_on_are_in_the_official_text():
    """Each rule the portal applies comes from a sentence of the Act."""
    text = _statute()
    for phrase in (
        "to the extent reasonably available",
        "Property insurance on the common facilities and controlled facilities",
        "The total amount of insurance after application of any deductibles shall be not less "
        "than 80% of the actual cash value of the insured property, exclusive of land, "
        "excavations, foundations and other items normally excluded from property policies.",
        "Comprehensive general liability insurance, including medical payments insurance, in "
        "an amount determined by the executive board but not less than any amount specified in "
        "the declaration",
        "notice of that fact to be hand delivered or sent prepaid by United States mail to all "
        "unit owners",
        "liability arising out of his membership in the association",
        "waives its right to subrogation under the policy against any unit owner or member of "
        "the owner's household",
        "No act or omission by any unit owner, unless acting within the scope of his authority "
        "on behalf of the association, will void the policy or be a condition to recovery",
        "primary insurance not contributing with the other insurance",
        "upon request, to any unit owner, mortgagee",
        "may not be canceled until 30 days after notice of the proposed cancellation has been "
        "mailed to the association, each unit owner and each mortgagee",
        "shall be levied by the executive board in accordance with section 5314(c)",
        "80% of the unit owners, including every owner of a unit or assigned limited common "
        "element which will not be rebuilt, vote not to rebuild",
    ):
        assert phrase in text, phrase


def test_the_d_terms_carry_every_condition_of_the_act():
    labels = {key: text for key, text, _sub in insurance.TERMS}
    assert "membership in the association" in labels["owners_insured"]
    assert "households" in labels["waiver_against_owners"]
    assert "act or omission" in labels["owner_acts_no_void"]
    assert "condition to recovery" in labels["owner_acts_no_void"]
    assert "acting for the association within their authority" in labels["owner_acts_no_void"]
    assert "not contributing" in labels["association_primary"]
    form = PolicyForm()
    assert "condition to recovery" in str(form.fields["owner_acts_no_void"].label)
    assert "not contributing" in str(form.fields["association_primary"].label)


def test_the_information_lines_follow_the_act():
    lines = " ".join(insurance.INFO_LINES)
    assert "to the extent reasonably available" in lines
    assert "certificates or memoranda of insurance to the association" in lines
    assert "on request, to any owner or mortgagee" in lines
    # (g): the insurer's 30 days run from mailing notice of the proposed cancellation.
    assert "may not cancel the policy until 30 days after it mails notice" in lines
    assert "each mortgagee it issued a certificate to" in lines
    # (j): the deductible is levied by the board under § 5314(c).
    assert "levied by the board under § 5314(c)" in lines and "self-insures" in lines


def test_the_lapse_letter_states_the_duty_as_the_act_does():
    # "calls for", not "requires", until counsel confirms § 5312 applies to this
    # community (owner, 0.93.0 review).
    day = datetime.date(2026, 6, 14)
    _subject, body = insurance.lapse_letter([("property", day)])
    assert "has not been in force since June 15, 2026" in body
    assert (
        "calls for the association to notify every owner promptly, by hand delivery or prepaid "
        "U.S. mail, when the insurance described in § 5312(a) is not maintained" in body
    )
    _subject, both = insurance.lapse_letter([("property", day), ("liability", day)])
    assert "general liability insurance have not been in force since" in both
    assert "commercial" not in both.casefold()


def test_the_law_notes_do_not_overstate_section_5312():
    claims = pa_law.GROUP_NOTES["Insurance claims"]
    # The 0.91.0 note said proceeds repair "unless the Declaration provides
    # otherwise"; the Act's exceptions are § 5312(h)'s three.
    assert "Declaration provides otherwise" not in claims
    assert "80% of the owners" in claims and "§ 5312(h)" in claims
    assert "not to a mortgagee" in claims and "§ 5314(c)" in claims
    second = pa_law.GUIDES["insurance.second_approval_cents"].law
    assert "Declaration says otherwise" not in second and "§ 5312(h)" in second
    for note in (
        pa_law.GROUP_NOTES["Renewals"],
        pa_law.GUIDES["renewals.insurance_reminder_days"].law,
    ):
        assert "cannot be obtained or is canceled" not in note
        assert "not maintained" in note
    value = pa_law.GUIDES["insurance.common_facilities_value_cents"].law
    assert "after deductibles" in value and "actual cash value" in value
    spec = REGISTRY["insurance.common_facilities_value_cents"]
    assert spec.label == "Actual cash value of the common facilities"
    assert "after deductibles" in spec.help and "normally excluded" in spec.help
