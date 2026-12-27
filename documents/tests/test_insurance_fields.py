"""Insurance policy fields, coverage lines and the requirements check (D205).

The declarations page's own fields (ACORD/ISO style) replace D199's Notes
stopgap; coverage parts and lines are repeatable rows with named slots; the
Declaration's or Bylaws' insurance requirements are governing rules with
citations, checked against the policies in force (the fidelity formula
against the current reserve balance); gaps reach the board's My items and
the board packet; the resale certificate reads the fields. Fictional data
only: every policy, company and amount below is made up.
"""

from __future__ import annotations

import datetime
import html
import importlib

import pytest
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from audit.models import AuditEvent
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from documents import insurance, renewals
from documents.models import (
    InsuranceCoverageLine,
    InsuranceCoveragePart,
    InsurancePolicy,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]

CARRIER = "Imaginary Casualty Company (test)"
GROUP = "Imaginary Insurance Group (test)"
NAMED = "Example Creek Community Association (test)"
TODAY = datetime.date(2026, 6, 15)  # the fixed_day fixture's day


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture
def manager():
    return make_member(roles=[Role.MANAGER])


@pytest.fixture
def auditor():
    return make_member(roles=[Role.AUDITOR])


def _term(**over):
    fields = {
        "kind": "package",
        "carrier": CARRIER,
        "policy_number": "PKG-0000-01",
        "coverage_cents": 100_000_000,
        "starts_on": TODAY - datetime.timedelta(days=100),
        "ends_on": TODAY + datetime.timedelta(days=265),
    }
    fields.update(over)
    return fields


LINES = [
    {
        "kind": "gl_occurrence",
        "part": "Commercial General Liability",
        "limit_cents": 100_000_000,
        "limit_basis": "occurrence",
    },
    {"kind": "gl_aggregate", "limit_cents": 200_000_000, "limit_basis": "aggregate"},
    {"kind": "gl_products", "limit_text": "Included", "limit_basis": "aggregate"},
    {"kind": "do_claim", "part": "Directors and Officers", "limit_cents": 50_000_000},
    {
        "kind": "property_blanket",
        "part": "Commercial Property",
        "limit_cents": 75_000_000,
        "deductible_cents": 500_000,
        "coinsurance_percent": 90,
        "valuation": "rc",
        "location": "1 Clubhouse Lane, Sample Township, PA (test)",
    },
    {"kind": "wind_hail", "deductible_cents": 1_000_000},
    {"kind": "other", "name": "Equipment breakdown", "limit_text": "See form"},
]
PARTS = [
    {"name": "Commercial General Liability", "premium_cents": 180_000},
    {"name": "Commercial Property", "premium_cents": 240_000},
]


def _package(board, lines=None, **over):
    return renewals.record_policy(
        actor=board,
        **_term(**over),
        insurer_group=GROUP,
        named_insured=NAMED,
        agency_name="Pretend Agency LLC (test)",
        agency_phone="(555) 010-0142",
        agency_code="TST-42",
        billing="agency",
        terrorism="excluded",
        additional_insureds=True,
        additional_insureds_text="Blanket additional insured (test form)",
        waiver_of_subrogation=False,
        mortgagees="Sample County Bank (test)",
        forms_endorsements="TST 00 01 Common policy conditions\nTST 00 02 Exclusion (test)",
        coverage_reduced=True,
        coverage_reduced_note="Wind/hail deductible raised (test).",
        audit_type="none",
        am_best_rating="A+ XV",
        issued_on=TODAY - datetime.timedelta(days=110),
        term_kind="renewal",
        parts=PARTS,
        lines=LINES if lines is None else lines,
    )


def _rule(key, value, board, citation="Declaration §11 (test)"):
    community.set_rule(key=key, value=value, citation=citation, actor=board)


# --- The model ------------------------------------------------------------------------------


def test_policy_fields_parts_and_lines_are_saved(board):
    p = _package(board)
    assert p.kind == "package" and p.get_kind_display() == "Package (several coverages)"
    assert (p.insurer_group, p.named_insured, p.agency_code) == (GROUP, NAMED, "TST-42")
    assert p.terrorism == "excluded" and p.additional_insureds is True
    assert p.waiver_of_subrogation is False and p.coverage_reduced is True
    assert p.am_best_rating == "A+ XV" and p.term_kind == "renewal"
    assert [x.name for x in p.coverage_parts.all()] == [
        "Commercial General Liability",
        "Commercial Property",
        "Directors and Officers",  # named by a line: added with no premium
    ]
    lines = list(p.coverage_lines.select_related("part"))
    assert [x.kind for x in lines] == [x["kind"] for x in LINES]
    assert lines[0].name == "General liability: each occurrence"  # a named line's label
    assert lines[0].part.name == "Commercial General Liability"
    assert lines[2].limit_cents is None and lines[2].limit_text == "Included"
    assert lines[4].coinsurance_percent == 90 and lines[4].valuation == "rc"
    event = AuditEvent.objects.get(action="renewals.policy_recorded")
    assert event.metadata["details"] == 18
    assert NAMED not in str(event.metadata)  # names only, never values
    saved = AuditEvent.objects.get(action="renewals.coverage_saved")
    assert saved.metadata == {"parts": 3, "lines": 7}


@pytest.mark.parametrize(
    "fields",
    [
        {"limit_cents": 100, "limit_text": "Included"},
        {"coinsurance_percent": 101},
        {"agreed_value_expires_on": TODAY, "valuation": "rc"},
    ],
)
def test_the_database_refuses_impossible_lines(board, fields):
    p = renewals.record_policy(actor=board, **_term())
    with pytest.raises(IntegrityError), transaction.atomic():
        InsuranceCoverageLine.objects.create(policy=p, kind="other", name="x (test)", **fields)


def test_a_named_line_is_once_per_policy(board):
    p = renewals.record_policy(actor=board, **_term())
    InsuranceCoverageLine.objects.create(policy=p, kind="fidelity", name="Fidelity (test)")
    InsuranceCoverageLine.objects.create(policy=p, kind="other", name="A (test)")
    InsuranceCoverageLine.objects.create(policy=p, kind="other", name="B (test)")
    with pytest.raises(IntegrityError), transaction.atomic():
        InsuranceCoverageLine.objects.create(policy=p, kind="fidelity", name="Again (test)")
    with pytest.raises(renewals.RenewalError, match="entered twice"):
        renewals.update_policy(
            p, actor=board, lines=[{"kind": "fidelity", "limit_cents": 1}] * 2, parts=[]
        )


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("agency_phone", "call us", "phone number"),
        ("agency_code", "<script>", "agency code"),
        ("am_best_rating", "AAA+", "AM Best"),
        ("billing", "both", "billing"),
        ("terrorism", "maybe", "terrorism"),
        ("named_insured", "x" * 201, "too long"),
        ("additional_insureds", "yes", "yes or no"),
    ],
)
def test_details_are_checked(board, field, value, message):
    with pytest.raises(renewals.RenewalError, match=f"(?i){message}"):
        renewals.record_policy(actor=board, **_term(), **{field: value})
    assert not InsurancePolicy.objects.exists()


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ({"kind": "other", "limit_cents": 100}, "Name each other"),
        ({"kind": "gl_occurrence", "limit_cents": 100, "limit_text": "Included"}, "not both"),
        ({"kind": "property_blanket", "limit_cents": 1, "coinsurance_percent": 120}, "percent"),
        ({"kind": "property_blanket", "limit_cents": 1, "limit_basis": "forever"}, "per"),
        ({"kind": "unknown", "limit_cents": 1}, "from the list"),
        (
            {"kind": "property_blanket", "limit_cents": 1, "agreed_value_expires_on": TODAY},
            "agreed value",
        ),
    ],
)
def test_lines_are_checked(board, line, message):
    with pytest.raises(renewals.RenewalError, match=message):
        renewals.record_policy(actor=board, **_term(), lines=[line], parts=[])
    assert not InsurancePolicy.objects.exists()


def test_blank_rows_are_left_out_and_a_correction_keeps_history(board):
    p = _package(board)
    renewals.update_policy(
        p,
        actor=board,
        parts=[{"name": "", "premium_cents": None}],
        lines=[
            {"kind": "fidelity", "limit_cents": 30_000_000},
            {"kind": "gl_aggregate"},  # a named slot left blank
            {"kind": "other"},
        ],
    )
    assert [x.kind for x in p.coverage_lines.all()] == ["fidelity"]
    assert not p.coverage_parts.exists()
    assert InsuranceCoverageLine.history.filter(history_type="-").count() == len(LINES)
    assert InsuranceCoveragePart.history.filter(history_type="-").count() == 3
    changed = AuditEvent.objects.get(action="renewals.policy_changed")
    assert changed.metadata["fields"] == "coverage"
    # The same rows again: nothing is written or audited.
    renewals.update_policy(
        p, actor=board, parts=[], lines=[{"kind": "fidelity", "limit_cents": 30_000_000}]
    )
    assert AuditEvent.objects.filter(action="renewals.policy_changed").count() == 1


def test_policies_cannot_be_deleted(board):
    p = _package(board)
    with pytest.raises(PermissionError):
        p.delete()


# --- The D199 Notes move (documents 0018) ---------------------------------------------------


def _migration():
    return importlib.import_module("documents.migrations.0018_insurance_policy_fields")


def test_notes_lines_move_to_their_fields_and_the_rest_stays():
    split = _migration().split_notes
    notes = (
        "Called the agent (typed).\n"
        f"Named insured: {NAMED}\n"
        "Agent or broker: Pretend Brokerage LLC (test)\n"
        "Additional insureds or mortgagees: Sample County Bank (test)"
    )
    found, left = split(notes, {})
    assert found == {"named_insured": NAMED, "agency_name": "Pretend Brokerage LLC (test)"}
    assert left == (
        "Called the agent (typed).\nAdditional insureds or mortgagees: Sample County Bank (test)"
    )
    # A field already filled, an empty or too long value: the line stays.
    assert split("Named insured: X (test)", {"named_insured": "Y"}) == (
        {},
        "Named insured: X (test)",
    )
    assert split("Named insured: ", {}) == ({}, "Named insured: ")
    assert split("Named insured: " + "x" * 201, {})[0] == {}
    assert split("", {}) == ({}, "")


def test_the_data_move_runs_over_recorded_policies(board):
    from django.apps import apps

    p = renewals.record_policy(
        actor=board, **_term(kind="general_liability"), notes=f"Named insured: {NAMED}\nKept"
    )
    q = renewals.record_policy(actor=board, **_term(kind="fidelity"), notes="Only typed")
    _migration().move_notes(apps, None)
    p.refresh_from_db()
    q.refresh_from_db()
    assert (p.named_insured, p.notes) == (NAMED, "Kept")
    assert (q.named_insured, q.notes) == ("", "Only typed")


# --- The requirements check -----------------------------------------------------------------
# The Act's own requirements (68 Pa.C.S. § 5312) are always checked; the
# Declaration, the Bylaws, a board resolution or a lender may add minimums.


def _recorded(on=TODAY):
    return {r.key: r for r in insurance.check(on).recorded}


def _act(on=TODAY):
    return {r.key: r for r in insurance.check(on).act}


def _compliant(board, **over):
    """A package that meets every § 5312 check: property, general liability
    with medical payments, and the (d) terms all yes."""
    medical = {"kind": "gl_medical", "limit_cents": 500_000, "limit_basis": "person"}
    return _package(
        board,
        lines=[*LINES, medical],
        owners_insured=True,
        waiver_against_owners=True,
        owner_acts_no_void=True,
        association_primary=True,
        **over,
    )


def test_the_silent_declaration_raises_no_flags_and_setup_is_complete(client, board):
    from community.rules import rules_needing_attention
    from core.my_items import items_for
    from governance import packet_sections as ps

    _compliant(board)
    _rule(
        "insurance.common_facilities_value_cents",
        "50000000",
        board,
        "Board resolution 2026-06-01 (test)",
    )
    # Setup (owner 2026-12-13): every setting in the group is optional, the
    # question included: nothing needs attention while blank.
    needing = {s.key for s in rules_needing_attention()}
    assert "insurance.req.documents" not in needing
    assert not needing & set(insurance.RULE_KEYS)
    _rule("insurance.req.documents", "none", board, "Declaration (silent on insurance) (test)")
    assert not {s.key for s in rules_needing_attention()} & {
        "insurance.req.documents",
        *insurance.RULE_KEYS,
    }
    chk = insurance.check(TODAY)
    assert chk.silent and chk.recorded == [] and not chk.lapsed
    assert [r.key for r in chk.all if r.gap] == []
    # No flags anywhere: the board's own amount is optional (no to-do).
    assert [i for i in items_for(board) if i.area == "Renewals"] == []
    summary, paragraphs = ps._insurance(_Item(), _ctx(board))
    text = "\n".join(str(p[1]) for p in paragraphs)
    assert "GAP" not in text and not summary.startswith("Below a noted minimum")
    assert "None noted (nothing is required here)." in text
    # The policy page says so.
    client.force_login(board)
    page = client.get(reverse("renewal_policy", args=[InsurancePolicy.objects.get().pk]))
    body = page.content.decode()
    assert 'data-testid="insurance-silent"' in body
    assert "No insurance minimums are noted" in body
    assert "Note a minimum" in body
    assert 'data-testid="insurance-law"' in body  # the Act, in one disclosure
    text = html.unescape(body)
    assert "counsel" not in text.lower()
    for line in insurance.INFO_LINES:  # (a), (f), (g) twice, (j): as the Act words them
        assert line in text


def _no_deductible():
    return [
        {**x, "deductible_cents": None} if x["kind"] == "property_blanket" else x
        for x in LINES
        if x["kind"] != "wind_hail"
    ]


def test_a1_property_against_80_percent_of_the_facilities_value(board):
    _package(board, lines=_no_deductible())  # property blanket limit $750,000
    assert _act()["act.a1"].status == insurance.UNKNOWN
    assert "Confirm with your agent" in _act()["act.a1"].found
    cite = "Board resolution 2026-06-01 (test)"
    _rule("insurance.common_facilities_value_cents", "90000000", board, cite)  # 80% = $720,000
    a1 = _act()["act.a1"]
    assert a1.status == insurance.MET and "$720,000.00" in a1.needed and cite in a1.needed
    _rule("insurance.common_facilities_value_cents", "100000000", board, cite)  # 80% = $800,000
    assert _act()["act.a1"].status == insurance.NOT_MET
    # A monument and open space: a small value is normal, met with no warning.
    _rule("insurance.common_facilities_value_cents", "4000000", board, cite)
    assert _act()["act.a1"].status == insurance.MET


def test_a1_measures_the_insurance_after_deductibles(board):
    """§ 5312(a)(1) (official text, 2026-12-11): the total amount of insurance
    after any deductibles is at least 80% of the actual cash value. The
    largest recorded property deductible ($10,000 wind/hail here) comes off
    the $750,000 limit: $740,000."""
    _package(board)
    cite = "Board resolution 2026-06-01 (test)"
    # $40,000 value: 80% is $32,000, met even after the deductible.
    _rule("insurance.common_facilities_value_cents", "4000000", board, cite)
    a1 = _act()["act.a1"]
    assert a1.status == insurance.MET
    assert "$740,000.00 after the largest recorded deductible ($10,000.00)" in a1.found
    assert "after deductibles" in a1.needed and "actual cash value" in a1.needed
    assert "excavations and foundations" in a1.needed
    # $930,000: 80% is $744,000. The limit reaches it, the limit less the
    # deductible does not: which deductible applies is the agent's answer.
    _rule("insurance.common_facilities_value_cents", "93000000", board, cite)
    a1 = _act()["act.a1"]
    assert a1.status == insurance.UNKNOWN and "Confirm with your agent" in a1.found
    assert "$750,000.00, but $740,000.00 after" in a1.found
    # $1,000,000: 80% is $800,000, more than the limit itself.
    _rule("insurance.common_facilities_value_cents", "100000000", board, cite)
    a1 = _act()["act.a1"]
    assert a1.status == insurance.NOT_MET and "$740,000.00 after" in a1.found


def test_a1_counts_a_property_policys_own_deductible(board):
    """A property policy with no lines: its own deductible is the one taken off."""
    _package(
        board,
        lines=[],
        kind="property",
        policy_number="PROP-01",
        coverage_cents=10_000_000,
        deductible_cents=2_500_000,
    )
    cite = "Board resolution 2026-06-01 (test)"
    _rule("insurance.common_facilities_value_cents", "10000000", board, cite)  # 80% = $80,000
    a1 = _act()["act.a1"]
    assert a1.status == insurance.UNKNOWN
    assert "$75,000.00 after the largest recorded deductible ($25,000.00)" in a1.found
    _rule("insurance.common_facilities_value_cents", "5000000", board, cite)  # 80% = $40,000
    assert _act()["act.a1"].status == insurance.MET


def test_a1_ignores_a_liability_only_packages_own_deductible(board):
    """0.93.0 review BUG-001: a package carrying no property (a general
    liability line only) keeps its own deductible off the property check."""
    _package(
        board,
        lines=[],
        kind="property",
        policy_number="PROP-01",
        coverage_cents=10_000_000,
        deductible_cents=0,
    )
    _package(
        board,
        kind="package",
        policy_number="PKG-GL",
        deductible_cents=5_000_000,
        lines=[{"kind": "gl_occurrence", "limit_cents": 100_000_000}],
    )
    cite = "Board resolution 2026-06-01 (test)"
    _rule("insurance.common_facilities_value_cents", "10000000", board, cite)  # 80% = $80,000
    a1 = _act()["act.a1"]
    assert a1.status == insurance.MET and "deductible" not in a1.found


def test_a1_and_a2_missing_name_the_owners_notice(board):
    """§ 5312(c) asks for notice whenever the insurance is not maintained,
    not only after a lapse: a missing required coverage says so."""
    _package(board, lines=[{"kind": "do_claim", "limit_cents": 50_000_000}], kind="d_and_o")
    act = _act()
    for key in ("act.a1", "act.a2"):
        assert act[key].status == insurance.NOT_MET
        assert "hand delivery or prepaid U.S. mail (§ 5312(c))" in act[key].found


def test_a1_80_percent_rounds_up_to_the_cent(board):
    """B-7 (0.91.0 review): 80% of $9,375,000.01 is $7,500,000.008: the
    limit must reach $7,500,000.01, never a cent under."""
    lines = [
        {**x, "limit_cents": 750_000_000} if x["kind"] == "property_blanket" else x
        for x in _no_deductible()
    ]
    _package(board, lines=lines)
    _rule("insurance.common_facilities_value_cents", "937500001", board, "Bylaws §8 (test)")
    a1 = _act()["act.a1"]
    assert "$7,500,000.01" in a1.needed and a1.status == insurance.NOT_MET


@pytest.mark.parametrize("printed", ["Excluded", "Not covered", "None", " none. "])
def test_a2_medical_payments_printed_as_an_exclusion_is_not_coverage(board, printed):
    """C-4 (0.91.0 review): "Excluded" is not medical payments coverage."""
    medical = {"kind": "gl_medical", "limit_text": printed, "limit_basis": "person"}
    _package(board, lines=[*LINES, medical])
    assert _act()["act.a2"].status == insurance.UNKNOWN


def test_a2_medical_payments_printed_as_included_counts(board):
    medical = {"kind": "gl_medical", "limit_text": "Included", "limit_basis": "person"}
    _package(board, lines=[*LINES, medical])
    assert _act()["act.a2"].status == insurance.MET


def test_an_excluded_gl_line_does_not_carry_liability(board):
    _lapsed_gl(board)
    lines = [{"kind": "gl_occurrence", "limit_text": "Excluded"}, *_no_deductible()[1:]]
    _package(board, lines=lines, kind="property")
    assert ("liability", TODAY - datetime.timedelta(days=1)) in insurance.check(TODAY).lapsed


def _lapsed_gl(board):
    return renewals.record_policy(
        actor=board,
        **_term(
            kind="general_liability",
            policy_number="GL-OLD-01",
            starts_on=TODAY - datetime.timedelta(days=366),
            ends_on=TODAY - datetime.timedelta(days=1),
        ),
    )


def test_a_package_without_lines_counts_liability_by_its_main_limit_and_no_false_lapse(board):
    """B-2 (0.91.0 review): a package recorded with no lines covers liability
    through its main limit, and its property is Unknown, never a lapse."""
    from core.my_items import items_for

    _lapsed_gl(board)
    _lapsed(board)
    _package(board, lines=[])
    chk = insurance.check(TODAY)
    assert chk.lapsed == []
    assert not [i for i in items_for(board) if "Notify all owners" in i.title]
    act = _act()
    assert act["act.a2"].status != insurance.NOT_MET
    assert act["act.a1"].status == insurance.UNKNOWN
    assert "Confirm with your agent" in act["act.a1"].found
    _rule(
        "insurance.req.gl_occurrence_cents",
        "100000000",
        board,
        "Board resolution 2026-06-01 (test)",
    )
    assert _recorded()["insurance.req.gl_occurrence_cents"].status == insurance.MET


def test_a_package_with_property_lines_only_counts_liability_by_its_main_limit(board):
    _lapsed_gl(board)
    _package(board, lines=[x for x in LINES if not x["kind"].startswith("gl_")])
    assert insurance.check(TODAY).lapsed == []
    assert _act()["act.a1"].status != insurance.NOT_MET


def test_recording_a_package_without_a_gl_line_warns_but_saves(client, manager):
    client.force_login(manager)
    response = client.post(
        reverse("renewal_policy_new"),
        _form_post(**{"lines-0-kind": "other", "lines-0-name": "Crime (test)"}),
        follow=True,
    )
    assert response.status_code == 200
    assert InsurancePolicy.objects.count() == 1
    shown = [str(m) for m in response.context["messages"]]
    assert any("no general liability each-occurrence line" in m for m in shown), shown


def test_the_facilities_value_help_names_a_source_the_rule_accepts(board):
    """C-8 (0.91.0 review): the help text's examples are citations that save."""
    from community.rules import REGISTRY

    spec = REGISTRY[insurance.FACILITIES_VALUE]
    assert '"Other: appraisal ..."' in spec.help
    _rule(insurance.FACILITIES_VALUE, "4000000", board, "Other: appraisal of 2026-05-01 (test)")


def test_a1_and_a2_without_any_policy_are_not_met(board):
    act = _act()
    assert act["act.a1"].status == act["act.a2"].status == insurance.NOT_MET
    # The board's amount is optional (owner 2026-12-13): not listed until noted.
    assert "insurance.req.gl_occurrence_cents" not in act and not _recorded()
    assert not any(k.startswith("act.d") for k in act)  # no policy carries the terms yet


def test_a2_needs_medical_payments_and_the_boards_amount(board):
    _package(board)  # no medical payments line
    assert _act()["act.a2"].status == insurance.UNKNOWN
    assert "insurance.req.gl_occurrence_cents" not in _recorded()
    _compliant(board, policy_number="PKG-0000-09")
    assert _act()["act.a2"].status == insurance.MET
    _rule(
        "insurance.req.gl_occurrence_cents",
        "200000000",
        board,
        "Board resolution 2026-05-01 (test)",
    )
    req = _recorded()["insurance.req.gl_occurrence_cents"]
    assert req.status == insurance.NOT_MET and req.source == "Board resolution"
    assert req.below and req.status_label == "Below the minimum you noted"
    assert req.tone == "info"
    _rule("insurance.req.gl_occurrence_cents", "100000000", board, "Declaration §11.2 (test)")
    assert _recorded()["insurance.req.gl_occurrence_cents"].status == insurance.MET


@pytest.mark.parametrize(
    ("answers", "status"),
    [
        ((True, True, True, True), insurance.MET),
        ((True, None, True, True), insurance.UNKNOWN),
        ((True, False, True, None), insurance.NOT_MET),
    ],
)
def test_d_policy_terms(board, answers, status):
    names = ("owners_insured", "waiver_against_owners", "owner_acts_no_void", "association_primary")
    _package(board, **dict(zip(names, answers, strict=True)))
    act = _act()
    assert act["act.d2"].status == status
    assert act["act.d1"].status == insurance.MET
    if status == insurance.UNKNOWN:
        assert act["act.d2"].found == "Confirm with your agent."


def test_recorded_requirements_carry_their_source(board):
    _package(board)
    _rule("insurance.req.gl_aggregate_cents", "300000000", board)  # $3,000,000: not met
    _rule("insurance.req.d_and_o", "required", board, "Bylaws Art. VIII (test)")
    _rule("insurance.req.fidelity", "required", board, "Lender: Sample Bank letter (test)")
    rec = _recorded()
    agg = rec["insurance.req.gl_aggregate_cents"]
    assert (agg.status, agg.found, agg.needed, agg.source) == (
        insurance.NOT_MET,
        "$2,000,000.00",
        "at least $3,000,000.00",
        "Declaration",
    )
    assert rec["insurance.req.d_and_o"].status == insurance.MET
    assert rec["insurance.req.d_and_o"].source == "Bylaws"
    fid = rec["insurance.req.fidelity"]
    assert fid.status == insurance.NOT_MET and fid.source == "Lender"
    assert not insurance.check(TODAY).silent


@pytest.mark.parametrize(
    ("citation", "ok"),
    [
        ("Declaration §11.2", True),
        ("Bylaws Art. VIII §4", True),
        ("68 Pa.C.S. § 5312(a)(2)", True),
        ("Board resolution 2026-12-01", True),
        ("Board resolution of March 3, 2026", True),
        ("Lender: Sample Bank, letter of 2026-01-05", True),
        ("Other: master lease §3", True),
        ("Board resolution", True),  # free text, no date needed (owner 2026-12-13)
        ("per the treasurer", True),
        ("2,000,000 aggregate: Lender", True),
        ("", True),  # a source is optional (owner 2026-12-13)
    ],
)
def test_a_requirement_names_its_source(board, citation, ok):
    _rule("insurance.req.gl_aggregate_cents", "100000000", board, citation)
    assert "insurance.req.gl_aggregate_cents" in _recorded()


def test_a_limit_printed_as_words_is_unknown_and_not_required_is_not_shown(board):
    renewals.record_policy(
        actor=board,
        **_term(kind="d_and_o"),
        lines=[{"kind": "do_claim", "limit_text": "See form"}],
        parts=[],
    )
    _rule("insurance.req.d_and_o_cents", "100000000", board)
    _rule("insurance.req.fidelity", "not_required", board)
    [req] = insurance.check(TODAY).recorded
    assert req.key == "insurance.req.d_and_o_cents" and req.status == insurance.UNKNOWN


def test_policies_out_of_force_and_older_records_count_as_recorded(board):
    # A general liability policy from before D205 (no lines): its own limit counts.
    renewals.record_policy(
        actor=board, **_term(kind="general_liability", coverage_cents=50_000_000)
    )
    # A package that ended yesterday counts for nothing.
    _package(
        board,
        starts_on=TODAY - datetime.timedelta(days=366),
        ends_on=TODAY - datetime.timedelta(days=1),
    )
    _rule("insurance.req.gl_occurrence_cents", "100000000", board)
    req = _recorded()["insurance.req.gl_occurrence_cents"]
    assert (req.status, req.found) == (insurance.NOT_MET, "$500,000.00")


@pytest.mark.parametrize(
    ("reserve", "monthly", "status"),
    [
        (20_000_000, 1_000_000, insurance.MET),  # 200,000 + 3 x 10,000 = 230,000 <= 250,000
        (24_000_000, 1_000_000, insurance.NOT_MET),  # 240,000 + 30,000 = 270,000 > 250,000
        (None, 1_000_000, insurance.UNKNOWN),  # the reserve balance is not known
    ],
)
def test_fidelity_formula_uses_the_reserve_balance(board, monkeypatch, reserve, monthly, status):
    from ledger import services as ledger

    calls = []

    def basis(day):
        calls.append(day)
        return reserve, monthly

    monkeypatch.setattr(ledger, "insurance_fidelity_basis", basis)
    renewals.record_policy(
        actor=board,
        **_term(kind="fidelity", coverage_cents=25_000_000),
        lines=[{"kind": "fidelity", "limit_cents": 25_000_000}],
        parts=[],
    )
    _rule("insurance.req.fidelity_months", "3", board, "Board resolution 2026-06-01 (test)")
    [req] = insurance.check(TODAY).recorded
    assert req.status == status and calls == [TODAY]
    assert req.source == "Board resolution"
    if reserve is not None:
        from core.money import format_cents

        assert f"= {format_cents(reserve + 3 * monthly)}" in req.needed
        assert "reserve balance" in req.needed


def test_fidelity_takes_the_larger_of_the_amount_and_the_formula(board, monkeypatch):
    from ledger import services as ledger

    monkeypatch.setattr(ledger, "insurance_fidelity_basis", lambda day: (10_000_000, 500_000))
    renewals.record_policy(
        actor=board, **_term(kind="fidelity", coverage_cents=20_000_000), lines=[], parts=[]
    )
    _rule("insurance.req.fidelity_cents", "25000000", board)  # $250,000
    _rule("insurance.req.fidelity_months", "3", board)  # $100,000 + $15,000
    needed, how, missing = insurance.fidelity_needed(TODAY)
    assert needed == 25_000_000 and not missing and "fixed amount" in how
    [req] = insurance.check(TODAY).recorded
    assert req.status == insurance.NOT_MET and req.found == "$200,000.00"


def test_fidelity_basis_reads_the_reserve_balance_and_every_homes_assessment(board):
    from ledger import services as ledger
    from ledger.models import ReservePlanSettings

    for _ in range(4):
        LotFactory()
    _rule("dues.monthly_cents", "12500", board)
    reserve, monthly = ledger.insurance_fidelity_basis(TODAY)
    assert reserve is None  # nothing typed and no books: not known
    homes = 4 + _lots_before()
    assert monthly == homes * ledger.monthly_assessment_cents(TODAY)
    plan = ReservePlanSettings.get()
    plan.starting_balance_cents = 8_000_000
    plan.save()
    reserve, _monthly = ledger.insurance_fidelity_basis(TODAY)
    assert reserve == 8_000_000


def _lots_before() -> int:
    from community.models import Lot

    return Lot.objects.unscoped("test: homes").count() - 4


def test_the_check_reads_policies_in_two_queries(board):
    for n in range(3):
        _package(board, policy_number=f"PKG-Q-{n}")
    with CaptureQueriesContext(connection) as q:
        insurance.check(TODAY)
    reads = [x for x in q.captured_queries if "documents_insurance" in x["sql"]]
    assert len(reads) == 2, [x["sql"][:80] for x in reads]


# --- § 5312(c): a lapse ---------------------------------------------------------------------


def _lapsed(board):
    return renewals.record_policy(
        actor=board,
        **_term(
            kind="property",
            starts_on=TODAY - datetime.timedelta(days=366),
            ends_on=TODAY - datetime.timedelta(days=1),
        ),
    )


def test_a_lapse_asks_the_board_to_notify_every_owner_never_sends(client, board, manager):
    from comms.models import Mailing
    from core.my_items import items_for

    _lapsed(board)
    chk = insurance.check(TODAY)
    assert chk.lapsed == [("property", TODAY - datetime.timedelta(days=1))]
    [item] = [i for i in items_for(board) if i.title == "Notify all owners (§ 5312(c))"]
    # The statute's notice duty stays an action item, in a warning tone (no
    # danger items, owner 2026-12-13).
    assert item.tone == "warning" and "Nothing is sent by itself" in item.detail
    assert item.url == reverse("paper_mail_new") + "?notice=insurance_lapse&everyone=1"
    assert not [i for i in items_for(manager) if "Notify all owners" in i.title]
    client.force_login(board)
    page = client.get(item.url)
    assert page.status_code == 200
    body = page.content.decode()
    assert "Notice: the association&#x27;s insurance is not in force" in body
    assert (
        "property insurance on the common and controlled facilities has not been in force since"
        in body
    )
    assert "68 Pa.C.S. § 5312(c)" in body
    assert 'value="all" checked' in body or 'value="all"\n' in body or "checked" in body
    assert not Mailing.objects.unscoped("test: none prepared").exists()
    renewals_page = client.get(reverse("renewals")).content.decode()
    assert 'data-testid="insurance-lapsed"' in renewals_page


def test_the_lapse_task_closes_once_the_letter_is_mailed_and_returns_after_30_days(client, board):
    from comms import papermail
    from comms.models import Mailing
    from documents.models import InsuranceLapseNotice

    make_member(lots=[LotFactory()])  # an owner to write to
    _lapsed(board)
    client.force_login(board)
    url = reverse("paper_mail_new") + "?notice=insurance_lapse&everyone=1"
    subject, body = insurance.lapse_letter(insurance.check(TODAY).lapsed)
    response = client.post(
        url,
        {
            "subject": subject,
            "body": body,
            "audience": "all",
            "step": "create",
            "notice": "insurance_lapse",
        },
    )
    assert response.status_code == 302, response.content.decode()[:2000]
    mailing = Mailing.objects.unscoped("test: the lapse letter").get()
    notice = InsuranceLapseNotice.objects.get()
    assert (notice.mailing_id, notice.coverage) == (mailing.pk, "property")
    event = AuditEvent.objects.get(action="renewals.lapse_notice_prepared")
    assert event.metadata == {"mailing_id": mailing.pk, "coverages": 1}

    def mine(day):
        return [
            i
            for i in renewals.my_items(board, day)
            if i.title in ("Notify all owners (§ 5312(c))", "Coverage still missing")
        ]

    # Prepared, not yet mailed: the task stays, pointing at the mailing.
    [task] = mine(TODAY)
    assert task.url == reverse("paper_mail_detail", args=[mailing.pk])
    assert f"mailing #{mailing.pk}" in task.detail
    # Marked mailed: the task closes.
    papermail.record_mailed(mailing, actor=board, mailed_on=TODAY)
    assert mine(TODAY) == []
    assert mine(TODAY + datetime.timedelta(days=29)) == []
    # 30 days on and still no coverage: a fresh reminder, no new letter.
    [again] = mine(TODAY + datetime.timedelta(days=30))
    assert again.title == "Coverage still missing"
    assert f"mailing #{mailing.pk}" in again.detail and "no new letter" in again.detail
    assert "paper_mail" not in again.url
    # Coverage recorded again: nothing.
    _package(board, ends_on=TODAY + datetime.timedelta(days=400))
    assert mine(TODAY + datetime.timedelta(days=30)) == []


def test_a_letter_marked_not_sent_leaves_the_task_open(client, board):
    from comms import papermail
    from comms.models import Mailing

    make_member(lots=[LotFactory()])
    _lapsed(board)
    client.force_login(board)
    subject, body = insurance.lapse_letter(insurance.check(TODAY).lapsed)
    client.post(
        reverse("paper_mail_new") + "?notice=insurance_lapse&everyone=1",
        {
            "subject": subject,
            "body": body,
            "audience": "all",
            "step": "create",
            "notice": "insurance_lapse",
        },
    )
    mailing = Mailing.objects.unscoped("test: the lapse letter").get()
    papermail.record_mailed(mailing, actor=board, discard=True)
    [task] = [i for i in renewals.my_items(board, TODAY) if "Notify all owners" in i.title]
    assert "notice=insurance_lapse" in task.url  # draft it again


@pytest.mark.parametrize("extra", [{"audience": "paper"}, {"audience": "all", "home": "single"}])
def test_the_lapse_notice_goes_only_to_every_owner(client, board, extra):
    """C-2 (owner decision, 0.91.0 review): the § 5312(c) notice always goes
    to every owner; paper-only or a single home is refused, nothing recorded."""
    from comms.models import Mailing
    from documents.models import InsuranceLapseNotice

    lot = LotFactory()
    make_member(lots=[lot])
    _lapsed(board)
    client.force_login(board)
    subject, body = insurance.lapse_letter(insurance.check(TODAY).lapsed)
    post = {"subject": subject, "body": body, "step": "create", "notice": "insurance_lapse"}
    post.update(extra)
    if post.get("home") == "single":
        post["home"] = str(lot.number)
    response = client.post(reverse("paper_mail_new") + "?notice=insurance_lapse", post)
    assert response.status_code == 400
    assert "goes to every owner" in response.content.decode()
    assert not Mailing.objects.unscoped("test: none").exists()
    assert not InsuranceLapseNotice.objects.exists()


def test_the_lapse_mailing_and_its_notice_record_land_together(client, board, monkeypatch):
    """E-1 (0.91.0 review): a failure recording the notice leaves no mailing."""
    from comms.models import Mailing
    from documents import services as doc_services

    make_member(lots=[LotFactory()])
    _lapsed(board)
    client.force_login(board)

    def boom(*a, **k):
        raise RuntimeError("recording failed (test)")

    monkeypatch.setattr(doc_services, "record_insurance_lapse_mailing", boom)
    subject, body = insurance.lapse_letter(insurance.check(TODAY).lapsed)
    client.raise_request_exception = False
    response = client.post(
        reverse("paper_mail_new") + "?notice=insurance_lapse&everyone=1",
        {
            "subject": subject,
            "body": body,
            "audience": "all",
            "step": "create",
            "notice": "insurance_lapse",
        },
    )
    assert response.status_code == 500
    assert not Mailing.objects.unscoped("test: rolled back").exists()


def test_no_lapse_letter_while_the_coverage_is_in_force(client, board):
    _lapsed(board)
    _package(board)  # a package with a property blanket line, in force
    assert insurance.check(TODAY).lapsed == []
    client.force_login(board)
    response = client.get(reverse("paper_mail_new") + "?notice=insurance_lapse&everyone=1")
    assert response.status_code == 302  # back to Paper mail with the reason
    from core.my_items import items_for

    assert not [i for i in items_for(board) if "Notify all owners" in i.title]


def test_the_lapse_letter_is_closed_to_those_who_may_not_see_insurance(client):
    from documents.services import insurance_lapse_letter

    assert insurance_lapse_letter() is None
    client.force_login(make_member(lots=[LotFactory()]))
    response = client.get(reverse("paper_mail_new") + "?notice=insurance_lapse")
    assert response.status_code in (302, 403, 404)


# --- My items and the board packet ----------------------------------------------------------


def _gap(board):
    _package(board)
    _rule("insurance.req.gl_aggregate_cents", "300000000", board)


def test_a_gap_is_on_the_boards_my_items_only(board, manager, auditor):
    from core.my_items import items_for

    _gap(board)
    mine = [i for i in items_for(board) if "minimum you noted" in i.title]
    # Advisory (owner 2026-12-13): one info line, never a danger item, and
    # nothing for the Act's own lines.
    assert len(mine) == 1 and mine[0].tone == "info"
    assert mine[0].title == "Below the minimum you noted: General liability aggregate"
    assert not [i for i in items_for(board) if i.tone == "danger"]
    assert mine[0].url.endswith("#insurance-requirements")
    for other in (manager, auditor, make_member()):
        assert not [
            i for i in items_for(other) if i.area == "Renewals" and "insurance" in i.title.lower()
        ]
    # Met again (the next renewal raised it): the item goes away.
    _rule("insurance.req.gl_aggregate_cents", "200000000", board)
    assert not [i for i in items_for(board) if "minimum you noted" in i.title]


def test_nothing_reaches_my_items_before_the_first_policy(board):
    from core.my_items import items_for

    assert insurance.check(TODAY).act  # the page still shows the Act's checks
    assert not [i for i in items_for(board) if i.area == "Renewals"]


def test_the_fidelity_formula_falling_below_reaches_my_items(board, monkeypatch):
    from core.my_items import items_for
    from ledger import services as ledger

    renewals.record_policy(
        actor=board,
        **_term(kind="fidelity", coverage_cents=25_000_000),
        lines=[{"kind": "fidelity", "limit_cents": 25_000_000}],
        parts=[],
    )
    _rule("insurance.req.fidelity_months", "3", board, "Board resolution 2026-06-01 (test)")
    monkeypatch.setattr(ledger, "insurance_fidelity_basis", lambda day: (20_000_000, 1_000_000))
    assert not [i for i in items_for(board) if "Fidelity" in i.title]
    # The reserve grew: the bond no longer covers the money held.
    monkeypatch.setattr(ledger, "insurance_fidelity_basis", lambda day: (30_000_000, 1_000_000))
    [item] = [i for i in items_for(board) if "Fidelity" in i.title]
    assert "minimum you noted" in item.title and "$330,000.00" in item.detail
    assert item.tone == "info"


class _Item:
    """An agenda item of the governance calendar's insurance topic (only
    what the packet section reads)."""

    source_key = "govcal:insurance_renewals"
    due_on = TODAY + datetime.timedelta(days=30)
    link_url = "/board/renewals/"


def _ctx(board, owner=False):
    from governance import packet_sections as ps

    return ps.Context(
        meeting=None, actor=board, audience=ps.OWNER if owner else ps.BOARD, as_of=TODAY
    )


def test_the_packets_insurance_section_flags_gaps_for_the_board_only(board):
    from governance import packet_sections as ps

    _gap(board)
    item = _Item()
    details = ps.details_for(item)
    assert details is ps._insurance
    summary, paragraphs = details(item, _ctx(board))
    text = "\n".join(str(p[1]) for p in paragraphs)
    # Advisory wording (owner 2026-12-13): no "GAP:" or "TO DO:" flags.
    assert summary.startswith("Below a noted minimum")
    assert "1 policy limit(s) below a minimum the board noted" in text
    assert "GAP" not in text and "TO DO" not in text and "Not met" not in text
    assert "Below the minimum you noted" in text and "General liability aggregate" in text
    assert "Declaration §11 (test)" in text and "Package (several coverages)" in text
    assert "counsel" not in text.lower()
    # An owner's copy: the date and authority only, no policy or gap.
    _summary, owner = details(item, _ctx(board, owner=True))
    owner_text = "\n".join(str(p[1]) for p in owner)
    assert "GAP" not in owner_text and CARRIER not in owner_text


def test_the_packet_section_with_no_policy_flags_the_acts_gaps(board):
    from governance import packet_sections as ps

    summary, paragraphs = ps._insurance(_Item(), _ctx(board))
    text = "\n".join(str(p[1]) for p in paragraphs)
    assert "None noted (nothing is required here)." in text
    assert "No policy in force is recorded" in text
    # The Act's lines are one short paragraph, never flagged as gaps.
    assert "What the law says" in text and "worth checking with the agent" in text
    assert "GAP" not in text and not summary.startswith("Below a noted minimum")


def test_the_packet_names_a_lapse(board):
    from governance import packet_sections as ps

    _lapsed(board)
    _summary, paragraphs = ps._insurance(_Item(), _ctx(board))
    text = "\n".join(str(p[1]) for p in paragraphs)
    assert "every owner is to be told promptly" in text


# --- The resale certificate -----------------------------------------------------------------


def test_resale_item_9_and_attachment_d_read_the_fields(board):
    from ledger import letters, resale

    _package(board)
    [p] = resale.current_insurance(TODAY)
    assert p["kind"] == "Package (several coverages)" and p["named_insured"] == NAMED
    assert p["terrorism"] == "Excluded" and p["additional_insureds"] is True
    line = letters._policy_line(p)
    assert line.startswith(f"Package (several coverages) with {CARRIER}: ")
    assert "General liability: each occurrence $1,000,000.00 per occurrence" in line
    assert "Property: blanket limit $750,000.00" in line

    class F:
        insurance = [p]

    text = "\n".join(str(x[1]) for x in letters.insurance_summary_paragraphs(F))
    for expected in (
        NAMED,
        "PKG-0000-01",
        "Pretend Agency LLC (test)",
        "A+ XV",
        "Included",
        "coinsurance 90%",
        "replacement cost",
        "1 Clubhouse Lane",
        "Terrorism coverage",
        "Coverage was reduced at renewal: Wind/hail deductible raised (test).",
    ):
        assert expected in text, expected
    assert "Sample County Bank" not in text  # mortgagees are not the buyer's business
    assert renewals.resale_insurance(None) == (100_000_000, CARRIER)


def test_resale_keeps_the_old_wording_for_a_policy_without_lines(board):
    from ledger import letters, resale

    renewals.record_policy(
        actor=board, **_term(kind="general_liability"), aggregate_cents=200_000_000
    )
    [p] = resale.current_insurance(TODAY)
    assert letters._policy_line(p).endswith(
        f"{CARRIER}, $1,000,000.00 per occurrence, $2,000,000.00 aggregate, "
        f"{letters._short(p['starts_on'])} to {letters._short(p['ends_on'])}"
    )


# --- Pages: who sees and who records --------------------------------------------------------


def _form_post(**over):
    data = {
        "kind": "package",
        "carrier": CARRIER,
        "insurer_group": GROUP,
        "coverage_cents": "1,000,000",
        "starts_on": "2026-07-01",
        "ends_on": "2027-07-01",
        "named_insured": NAMED,
        "agency_phone": "555-010-0142",
        "terrorism": "included",
        "additional_insureds": "true",
        "waiver_of_subrogation": "unknown",
        "parts-TOTAL_FORMS": "1",
        "parts-INITIAL_FORMS": "0",
        "parts-0-name": "Commercial General Liability",
        "parts-0-premium_cents": "1,800.00",
        "lines-TOTAL_FORMS": "3",
        "lines-INITIAL_FORMS": "0",
        "lines-0-kind": "gl_occurrence",
        "lines-0-part": "Commercial General Liability",
        "lines-0-limit_cents": "1,000,000.00",
        "lines-0-limit_basis": "occurrence",
        "lines-1-kind": "gl_aggregate",
        "lines-2-kind": "other",
        "lines-2-name": "Hired auto (test)",
        "lines-2-limit_text": "Included",
    }
    data.update(over)
    return data


def test_record_a_policy_with_its_lines_from_the_page(client, manager):
    client.force_login(manager)
    page = client.get(reverse("renewal_policy_new")).content.decode()
    assert 'data-testid="coverage-form"' in page
    assert "General liability: each occurrence" in page and "Wind/hail deductible" in page
    response = client.post(reverse("renewal_policy_new"), _form_post())
    assert response.status_code == 302, response.content.decode()[:2000]
    p = InsurancePolicy.objects.get()
    assert (p.named_insured, p.terrorism, p.additional_insureds) == (NAMED, "included", True)
    assert p.waiver_of_subrogation is None
    assert [(x.kind, x.limit_cents, x.limit_text) for x in p.coverage_lines.all()] == [
        ("gl_occurrence", 100_000_000, ""),
        ("other", None, "Included"),
    ]
    assert p.coverage_parts.get().premium_cents == 180_000
    page = client.get(reverse("renewal_policy", args=[p.pk])).content.decode()
    assert 'data-testid="policy-details"' in page and 'data-testid="policy-coverage"' in page
    assert "Hired auto (test)" in page and NAMED in page


def test_a_bad_line_keeps_the_form_and_saves_nothing(client, board):
    client.force_login(board)
    response = client.post(
        reverse("renewal_policy_new"),
        _form_post(**{"lines-0-limit_text": "Included"}),  # an amount and words: refused
    )
    assert response.status_code == 200
    assert "not both" in response.content.decode()
    assert not InsurancePolicy.objects.exists()


def test_a_form_sent_without_the_coverage_rows_keeps_the_recorded_lines(client, board):
    p = _package(board)
    client.force_login(board)
    data = {k: v for k, v in _form_post().items() if not k.startswith(("parts-", "lines-"))}
    response = client.post(reverse("renewal_policy", args=[p.pk]), data)
    assert response.status_code == 302
    assert p.coverage_lines.count() == len(LINES)


def test_auditor_reads_and_cannot_record(client, board, auditor):
    p = _package(board)
    client.force_login(auditor)
    page = client.get(reverse("renewal_policy", args=[p.pk]))
    assert page.status_code == 200
    body = page.content.decode()
    assert 'data-testid="policy-coverage"' in body and 'data-testid="coverage-form"' not in body
    assert client.post(reverse("renewal_policy", args=[p.pk]), _form_post()).status_code == 403
    assert client.get(reverse("renewal_policy_new")).status_code == 403
    assert client.post(reverse("renewal_policy_new"), _form_post()).status_code == 403
    assert InsurancePolicy.objects.count() == 1


def test_owners_and_tenants_never_see_policies(client, board):
    p = _package(board)
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    for url in (
        reverse("renewal_policy", args=[p.pk]),
        reverse("renewal_policy_new"),
        reverse("renewals"),
    ):
        assert client.get(url).status_code in (403, 404), url
    assert client.post(reverse("renewal_policy", args=[p.pk]), _form_post()).status_code in (
        403,
        404,
    )
    p.refresh_from_db()
    assert p.carrier == CARRIER
    client.force_login(board)
    assert client.get(reverse("renewal_policy", args=[999_999])).status_code == 404


def test_the_requirements_card_and_where_to_enter_them(client, board, manager):
    _gap(board)
    client.force_login(board)
    page = client.get(reverse("renewals")).content.decode()
    assert 'id="insurance-requirements"' in page and "Below the minimum you noted" in page
    assert (
        "Not met" not in page
        and "tone-danger"
        not in page.split('data-testid="insurance-requirements"')[1].split("</section>")[0]
    )
    assert reverse("setup_step", args=["records"]) in page
    client.force_login(manager)
    page = client.get(reverse("renewals")).content.decode()
    assert "Below the minimum you noted" in page
    assert reverse("setup_step", args=["records"]) not in page


def test_the_next_term_carries_the_agency_and_the_lines(client, board):
    p = _package(board)
    client.force_login(board)
    page = client.get(f"{reverse('renewal_policy_new')}?renews={p.pk}").content.decode()
    assert "Pretend Agency LLC (test)" in page and 'value="750,000.00"' in page
    assert 'value="renewal" selected' in page


def test_policy_page_query_budget_does_not_grow_with_lines(client, board):
    """Fixed data: a policy with seven lines costs what one with one line
    costs (no query per line or part)."""
    few = renewals.record_policy(actor=board, **_term(), lines=[LINES[0]], parts=[PARTS[0]])
    many = _package(board, policy_number="PKG-0000-02")
    client.force_login(board)
    counts = []
    for p in (few, many):
        url = reverse("renewal_policy", args=[p.pk])
        client.get(url)
        with CaptureQueriesContext(connection) as q:
            assert client.get(url).status_code == 200
        counts.append(len(q))
    assert counts[1] <= counts[0], counts


# --- Setup wizard -----------------------------------------------------------------------------


def test_requirements_are_on_the_setup_step_optional_and_cited(client, board):
    from community.rules import REGISTRY, rules_needing_attention

    keys = (*insurance.RULE_KEYS, insurance.FACILITIES_VALUE, insurance.DOCUMENTS_ANSWER)
    for key in keys:
        spec = REGISTRY[key]
        assert spec.group == "Insurance requirements" and spec.default is None and spec.cited
        assert spec.optional, key  # every one, the question too (owner 2026-12-13)
    needing = {s.key for s in rules_needing_attention()}
    assert not needing & set(keys)
    client.force_login(board)
    page = client.get(reverse("setup_step", args=["records"])).content.decode()
    for key in keys:
        assert key in page, key
    assert "No: the documents set no minimums" in page
    # A minimum recorded with or without a citation needs no attention.
    community.set_rule(
        key="insurance.req.d_and_o", value="required", citation="Bylaws §4 (test)", actor=board
    )
    assert "insurance.req.d_and_o" not in {s.key for s in rules_needing_attention()}


def test_requirements_are_not_a_control_guard():
    from core import rule_guard

    assert "Insurance requirements" in rule_guard.NOT_CONTROL_GROUPS
    assert SYSTEM  # the guard's own tests cover the classification


def test_a1_keeps_why_it_is_unknown_when_a_deductible_is_recorded(board):
    """0.93.0 review: a property limit printed as text only keeps its
    "Confirm with your agent" when a deductible is also recorded, and the
    measure says a percentage deductible is not counted."""
    _package(board)  # property blanket $750,000, wind/hail deductible $10,000
    _package(
        board,
        lines=[{"kind": "property_blanket", "limit_text": "Per schedule on file"}],
        kind="property",
        policy_number="PROP-02",
    )
    cite = "Board resolution 2026-06-01 (test)"
    _rule("insurance.common_facilities_value_cents", "100000000", board, cite)  # 80% = $800,000
    a1 = _act()["act.a1"]
    assert a1.status == insurance.UNKNOWN
    assert "a limit printed as text only" in a1.found and "Confirm with your agent" in a1.found
    assert "after the largest recorded deductible ($10,000.00)" in a1.found
    assert "percentage deductible" in a1.needed


@pytest.mark.parametrize(("recorded", "rows"), [(0, 2), (10, 12), (11, 12), (12, 12)])
def test_a_policy_with_many_parts_can_still_be_saved(recorded, rows):
    """#406: two blank rows more than the form allows, and it refused every save."""
    from documents.renewal_views import _coverage_initial

    parts, _lines = _coverage_initial(
        reading_rows=([{"name": f"Part {n}"} for n in range(recorded)], [])
    )
    assert len(parts) == rows


def test_a_part_named_only_on_a_line_counts_toward_the_limit():
    parts = [{"name": f"Part {n}", "premium_cents": None} for n in range(insurance.MAX_PARTS)]
    line = {"kind": "other", "name": "Extra", "limit_cents": 100, "part": "One more"}
    with pytest.raises(insurance.InsuranceError, match="coverage parts"):
        insurance.clean_coverage(parts, [line])
