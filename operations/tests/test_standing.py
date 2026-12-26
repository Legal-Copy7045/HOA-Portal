"""Automations (D-AUTOMATIONS): who turns one on, off or sets its tolerance, and the page."""

from __future__ import annotations

import dataclasses

import pytest
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, transaction
from django.urls import reverse
from django.utils.module_loading import import_string

from audit.actions import ACTIONS
from community.models import Office, OfficeHolding, Role
from community.tests.factories import LotFactory, days_ago, make_member
from core import approval_rules, my_items, policy
from core.append_only import AppendOnlyError
from core.models import BoardPermissionMatrix
from core.scoping import system_access
from operations import bill_auto, standing, standing_acts, vendor_onboarding
from operations.models import ExpenseCategory, StandingApproval, StandingApprovalStep, Vendor
from operations.standing import SPECS, StandingError

pytestmark = pytest.mark.django_db

URL = "/settings/automations/"
ROUTINE = {"expected_cents": 50_000, "tolerance_percent": 10, "year_cents": 600_000}


@pytest.fixture
def w(monkeypatch):
    monkeypatch.setattr(bill_auto, "not_ready", lambda: "")
    out = {name: make_member(board=True) for name in ("treasurer", "president", "director")}
    with system_access("test: offices"):
        for name in ("treasurer", "president"):
            OfficeHolding.objects.create(
                person=out[name].person, office=Office(name), start_date=days_ago(30)
            )
    policy.invalidate_roles()
    out["vendor"] = Vendor.objects.create(name="Pretend Lawns LLC (test)")
    out["cat"] = ExpenseCategory.objects.create(code="5200", name="Landscaping")
    return out


def routine(w, *, actor="director", **over):
    limits = {k: v for k, v in {**ROUTINE, **over}.items() if v is not None}
    return standing.propose(
        "bills_routine",
        limits=limits,
        category_id=w["cat"].pk,
        vendor=w["vendor"],
        actor=w[actor],
    )


def approved(w, **over):
    row = routine(w, **over)
    standing.approve(row.pk, actor=w["president"])
    return row


def test_every_automation_is_complete():
    """Its page exists, its functions import, and it is off until approved."""
    for spec in SPECS.values():
        assert spec.url.startswith("/") and spec.does and spec.exceptions and spec.asks
        for dotted in (spec.check, spec.not_ready, spec.refuse, spec.recent):
            if dotted:
                import_string(dotted)
        assert spec.rule in approval_rules.REGISTRY and spec.permission in policy.PERMISSIONS
        assert not standing.states(spec.kind)
    assert {"standing.proposed", "standing.step", "invoice.routine_approved"} <= set(ACTIONS)


def test_a_different_board_member_turns_it_on(w):
    row = standing.propose("bills_enter", limits={"over_percent": 20}, actor=w["director"])
    assert standing.in_force("bills_enter") is None and not standing.still(row.pk)
    assert any("Approve the portal" in i.title for i in my_items.items_for(w["president"]))
    assert not any("Approve the portal" in i.title for i in my_items.items_for(w["director"]))
    with pytest.raises(StandingError):
        standing.approve(row.pk, actor=w["director"])
    standing.approve(row.pk, actor=w["president"])
    st = standing.in_force("bills_enter")
    assert st.approval == row and st.how == "second" and not st.alone and standing.still(row.pk)
    with pytest.raises(StandingError):
        standing.approve(row.pk, actor=w["treasurer"])


@pytest.mark.parametrize("role", ["manager", "auditor", "sysadmin", "owner"])
def test_nobody_but_the_board_decides(w, client, role):
    row = routine(w)
    who = make_member(lots=[LotFactory()]) if role == "owner" else make_member(roles=[Role(role)])
    for step in (
        lambda: routine(w | {"x": who}, actor="x"),
        lambda: standing.approve(row.pk, actor=who),
        lambda: standing.stop(row.pk, actor=who),
        lambda: standing.cite(row.pk, note="Resolution 1", actor=who),
        lambda: standing.set_tolerances(row.pk, {"tolerance_percent": 1}, actor=who),
    ):
        with pytest.raises(PermissionDenied):
            step()
    client.force_login(who)
    assert client.get(URL).status_code == 403
    assert client.post(URL, {"action": "stop", "approval": row.pk}).status_code == 403


def test_raising_a_limit_needs_approval_and_lowering_one_doesnt(w):
    first = approved(w)
    higher = routine(w, year_cents=700_000)
    assert standing.in_force("bills_routine", w["vendor"].pk).approval == first
    lower = routine(w, year_cents=550_000)
    st = standing.in_force("bills_routine", w["vendor"].pk)
    assert st.approval == lower and st.how == "second"  # it stands on the board's approval
    with pytest.raises(StandingError):  # the newest proposal replaced it
        standing.approve(higher.pk, actor=w["president"])
    for looser in ({"tolerance_percent": 11}, {"expected_cents": 51_000}):
        assert standing.state(routine(w, **{"year_cents": 550_000, **looser})).status == "waiting"
    # A tolerance in dollars beside the percent only narrows it.
    tighter = routine(w, year_cents=550_000, tolerance_cents=1_000)
    assert standing.state(tighter).status == "approved"
    # Taking the percent away leaves $10 of room: narrower than 10% of $500.
    assert (
        standing.state(
            routine(w, year_cents=550_000, tolerance_cents=1_000, tolerance_percent=None)
        ).status
        == "approved"
    )
    # Taking both away approves the exact amount only.
    exact = routine(w, year_cents=550_000, tolerance_percent=None)
    assert standing.state(exact).status == "approved"


def test_another_expense_line_needs_approval(w):
    approved(w)
    other = ExpenseCategory.objects.create(code="5300", name="Snow removal")
    row = standing.propose(
        "bills_routine",
        limits=ROUTINE,
        category_id=other.pk,
        vendor=w["vendor"],
        actor=w["director"],
    )
    assert standing.state(row).status == "waiting"


def test_any_board_member_turns_it_off_at_once(w):
    row = approved(w)
    assert standing.stop(row.pk, actor=w["director"]) == "approved"
    assert standing.in_force("bills_routine", w["vendor"].pk) is None
    with pytest.raises(StandingError):
        standing.stop(row.pk, actor=w["president"])


@pytest.mark.parametrize("office", ["treasurer", "president"])
def test_either_office_sets_the_tolerance_within_the_maximum(w, office, monkeypatch):
    from core import delayed

    told = []
    monkeypatch.setattr(delayed, "tell_board", lambda *a: told.append(a))
    row = approved(w)
    assert [t[0] for t in told] == ["An automation was turned on"]
    told.clear()
    st = standing.set_tolerances(row.pk, {"tolerance_percent": 4}, actor=w[office])
    assert st.limits["tolerance_percent"] == 4 and st.approval.limits["tolerance_percent"] == 10
    assert "4% (was 10%; the board approved at most 10%)" in told[0][1]
    standing.set_tolerances(row.pk, {"tolerance_percent": 10}, actor=w[office])
    assert standing.in_force("bills_routine", w["vendor"].pk).limits == ROUTINE
    with pytest.raises(StandingError, match="at most 10%"):
        standing.set_tolerances(row.pk, {"tolerance_percent": 11}, actor=w[office])
    # Nothing else is set this way.
    standing.set_tolerances(row.pk, {"tolerance_percent": 0, "year_cents": 9**9}, actor=w[office])
    assert standing.in_force("bills_routine", w["vendor"].pk).limits["year_cents"] == 600_000
    assert len(told) == 3


def test_another_board_member_doesnt_set_the_tolerance(w):
    row = approved(w)
    with pytest.raises(PermissionDenied):
        standing.set_tolerances(row.pk, {"tolerance_percent": 4}, actor=w["director"])
    assert not standing.may_set_tolerances(standing.state(row), w["director"])
    standing.stop(row.pk, actor=w["director"])
    with pytest.raises(StandingError):
        standing.set_tolerances(row.pk, {"tolerance_percent": 4}, actor=w["treasurer"])


def test_a_member_the_vendors_disclosure_names_takes_no_step(w, monkeypatch):
    row = routine(w)
    named = {w["president"].pk, w["treasurer"].pk}
    monkeypatch.setattr(
        vendor_onboarding, "person_conflicted", lambda user, vendor_id: user.pk in named
    )
    assert not standing.decidable(standing.state(row), w["president"])
    with pytest.raises(StandingError):
        standing.approve(row.pk, actor=w["president"])
    with pytest.raises(StandingError):
        routine(w, actor="treasurer")
    third = make_member(board=True)
    standing.approve(row.pk, actor=third)
    with pytest.raises(StandingError):
        standing.set_tolerances(row.pk, {"tolerance_percent": 4}, actor=w["treasurer"])


def test_set_alone_in_setup_mode_or_as_the_only_member_is_marked_until_a_resolution(
    w, monkeypatch, client
):
    monkeypatch.setattr(approval_rules, "fallback", lambda *a, **k: approval_rules.BASIS_SETUP)
    row = routine(w)
    monkeypatch.undo()
    st = standing.in_force("bills_routine", w["vendor"].pk)
    assert st.approval == row and st.alone
    lower = routine(w, year_cents=500_000)  # lowering it doesn't hide who set it
    assert standing.state(lower).alone
    client.force_login(w["director"])
    page = client.get(URL).content.decode()
    assert f'data-testid="auto-cite-{lower.pk}"' in page and "alone on" in page
    client.post(URL, {"action": "cite", "approval": lower.pk, "note": "Resolution 2027-02"})
    page = client.get(URL).content.decode()
    assert "Resolution 2027-02" in page and "auto-cite" not in page


@pytest.mark.parametrize(
    "limits",
    [
        {},
        {"over_percent": 101},
        {"over_percent": -1},
        {"over_percent": "20"},
    ],
)
def test_a_wrong_limit_is_refused(w, limits):
    with pytest.raises(StandingError):
        standing.propose("bills_enter", limits=limits, actor=w["director"])
    assert not StandingApproval.objects.exists()


def test_it_cant_be_turned_on_before_it_can_work(w, monkeypatch):
    monkeypatch.setattr(bill_auto, "not_ready", lambda: "AI reading must be on first.")
    with pytest.raises(StandingError, match="AI reading"):
        standing.propose("bills_enter", limits={"over_percent": 20}, actor=w["director"])
    with pytest.raises(StandingError, match="Bank feeds"):
        standing.propose("bills_pay", actor=w["director"])


def test_nothing_recorded_is_edited(w):
    row = approved(w)
    row.limits = {}
    with pytest.raises(AppendOnlyError):
        row.save()
    with pytest.raises(DatabaseError), transaction.atomic():
        StandingApprovalStep.objects.filter(approval=row)._raw_delete("default")


def test_the_page_from_proposing_to_turning_off(w, client):
    client.force_login(w["director"])
    page = client.get(URL).content.decode()
    assert page.count(">Off<") >= 3 and "Set on other pages" in page
    r = client.post(
        URL,
        {
            "action": "propose",
            "kind": "bills_routine",
            "vendor": w["vendor"].pk,
            "category": w["cat"].pk,
            "expected_cents": "500",
            "tolerance_percent": "10",
            "tolerance_cents": "",
            "year_cents": "6,000.00",
        },
    )
    assert r.url == f"{URL}#bills_routine" and reverse("automations") == URL
    row = StandingApproval.objects.get()
    assert row.limits == ROUTINE
    assert "waiting for another board member" in client.get(URL).content.decode()
    client.force_login(w["treasurer"])
    page = client.get(URL).content.decode()
    # What waits is the first thing on the page.
    assert page.index("auto-waiting-bills_routine") < page.index("auto-bills_enter")
    client.post(URL, {"action": "approve", "approval": row.pk})
    page = client.get(URL).content.decode()
    assert "Pretend Lawns LLC (test)" in page and f"auto-tolerance-{row.pk}" in page
    client.post(URL, {"action": "tolerance", "approval": row.pk, "tolerance_percent": "3"})
    assert "3% (at most 10%)" in client.get(URL).content.decode()
    client.force_login(w["director"])
    page = client.get(URL).content.decode()
    assert f"auto-tolerance-{row.pk}" not in page
    client.post(URL, {"action": "stop", "approval": row.pk})
    assert standing.in_force("bills_routine", w["vendor"].pk) is None


@pytest.mark.parametrize(
    "post",
    [
        {},
        {"action": "propose", "kind": "nope"},
        {"action": "propose", "kind": "bills_routine"},
        {"action": "propose", "kind": "bills_enter", "over_percent": "lots"},
        {"action": "approve", "approval": "999999"},
        {"action": "tolerance", "approval": "x"},
    ],
)
def test_a_wrong_post_changes_nothing(w, client, post):
    client.force_login(w["director"])
    assert client.post(URL, post).status_code == 302
    assert not StandingApproval.objects.exists()


def test_lowering_a_limit_keeps_the_officers_tolerance(w):
    row = approved(w)
    standing.set_tolerances(row.pk, {"tolerance_percent": 2}, actor=w["treasurer"])
    with pytest.raises(StandingError, match="Nothing was changed"):
        routine(w)
    lower = routine(w, year_cents=500_000)
    now = standing.in_force("bills_routine", w["vendor"].pk)
    assert now.approval == lower and now.limits["tolerance_percent"] == 2
    assert now.set_by is None  # nobody set it here: it was carried over
    # Within the board's maximum, but outside what counts now: a second member decides.
    routine(w, expected_cents=48_000, tolerance_percent=5, year_cents=500_000)
    assert standing.in_force("bills_routine", w["vendor"].pk).approval == lower


def test_a_lowered_one_keeps_its_people_and_resolution(w):
    row = approved(w)
    standing.cite(row.pk, note="Resolution 2027-02", actor=w["director"])
    routine(w, actor="treasurer", year_cents=500_000)
    lower = routine(w, actor="treasurer", year_cents=450_000)
    st = standing.in_force("bills_routine", w["vendor"].pk)
    assert st.approval == lower and st.resolution == "Resolution 2027-02"
    assert st.people == {w["director"], w["president"]} and row.pk in st.chain


def test_declining_on_an_old_page_never_turns_one_off(w, client):
    row = approved(w)
    client.force_login(w["treasurer"])
    client.post(URL, {"action": "stop", "approval": row.pk, "seen": "waiting"})
    assert standing.still(row.pk)


def test_one_that_can_no_longer_work_says_so(w, client, monkeypatch):
    approved(w)
    monkeypatch.setitem(
        standing.SPECS,
        "bills_routine",
        dataclasses.replace(
            standing.SPECS["bills_routine"], not_ready="operations.tests.test_standing.broken"
        ),
    )
    client.force_login(w["director"])
    page = client.get(reverse("automations")).content.decode()
    assert "On, not working" in page and "It does nothing now. Turn on Bank feeds first." in page
    routine(w, year_cents=500_000)  # its limits can still be lowered
    assert standing.in_force("bills_routine", w["vendor"].pk).limits["year_cents"] == 500_000


def broken() -> str:
    return "Turn on Bank feeds first."


# --- Leftovers of 0.187.0 (#741) ------------------------------------------------------------


def test_nothing_is_saved_under_one_turned_off_or_changed_meanwhile(w):
    first = approved(w)
    before = standing.in_force("bills_routine", w["vendor"].pk)
    assert standing.hold(before) and standing_acts.record(before, "x:1")
    routine(w, year_cents=550_000)  # lowered at once
    now = standing.in_force("bills_routine", w["vendor"].pk)
    assert not standing.hold(before) and not standing_acts.record(before, "x:2")
    assert standing.hold(now) and not standing_acts.record(now, "x:1")  # done before
    standing.set_tolerances(now.approval.pk, {"tolerance_percent": 5}, actor=w["treasurer"])
    assert not standing.hold(now)
    last = standing.in_force("bills_routine", w["vendor"].pk)
    standing.stop(last.approval.pk, actor=w["director"])
    assert not standing.hold(last) and not standing_acts.record(last, "x:3")
    assert standing_acts.keys("bills_routine", "x:") == {"x:1"} and first.pk


def test_every_board_member_stops_one_when_turning_one_on_is_narrowed(w, client):
    row = approved(w)
    waiting = standing.propose("bills_enter", limits={"over_percent": 20}, actor=w["president"])
    BoardPermissionMatrix.objects.create(
        narrowed={
            "community.manage_rules": ["president", "treasurer"],
            "automation.stop": ["president"],  # never narrowed
        }
    )
    policy.invalidate_roles()
    with pytest.raises(PermissionDenied):
        routine(w, year_cents=550_000)
    client.force_login(w["director"])
    page = client.get(URL).content.decode()
    assert "Turn off" in page and "Decline" in page
    assert "Propose" not in page.split('data-testid="auto-elsewhere"')[0].replace("Proposed by", "")
    client.post(URL, {"action": "stop", "approval": row.pk})
    client.post(URL, {"action": "stop", "approval": waiting.pk, "seen": "waiting"})
    assert not standing.states()
    client.force_login(w["treasurer"])
    assert "Propose turning it on" in client.get(URL).content.decode()


def test_the_whole_board_hears_when_one_is_turned_on_and_off(
    w, mailoutbox, django_capture_on_commit_callbacks
):
    """#702: the third board member saw it only by opening Automations."""
    row = routine(w)
    with django_capture_on_commit_callbacks(execute=True):
        standing.approve(row.pk, actor=w["president"])
    on = [m for m in mailoutbox if "An automation was turned on" in m.subject]
    assert {a for m in on for a in m.to} >= {w["treasurer"].email}
    assert "Pretend Lawns LLC (test)" in on[0].body
    mailoutbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        standing.stop(row.pk, actor=w["director"])
    assert any("An automation was turned off" in m.subject for m in mailoutbox)


def test_declining_one_that_waits_emails_nobody_twice(
    w, mailoutbox, django_capture_on_commit_callbacks
):
    row = routine(w)
    with django_capture_on_commit_callbacks(execute=True):
        standing.stop(row.pk, actor=w["president"])
    assert not [m for m in mailoutbox if "was turned" in m.subject]


@pytest.mark.parametrize("could", [True, False])
def test_the_page_says_who_can_approve_what_was_just_proposed(w, client, monkeypatch, could):
    """In setup mode it named another board member, and the same person could approve."""
    monkeypatch.setattr(approval_rules, "starter_could_finish", lambda *a, **k: could)
    client.force_login(w["director"])
    page = client.post(
        URL, {"action": "propose", "kind": "bills_enter", "over_percent": "20"}, follow=True
    ).content.decode()
    assert ("you can press Approve here" in page) is could
    assert ("once another board member approves it" in page) is not could
