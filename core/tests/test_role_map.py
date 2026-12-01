"""Who can do what (D113): the role map is generated from core.policy."""

import pathlib

import pytest
from django.urls import reverse

from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import conflicts, policy, role_map
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db


def _cell(data, action, role):
    for area in data["areas"]:
        for row in area["rows"]:
            if row["action"] == action:
                return next(c for c in row["cells"] if c["role"] == role)
    raise AssertionError(f"{action} not in the map")


# --- Generated from the policy -----------------------------------------------------------


def test_every_policy_action_has_a_label_and_one_area():
    missing = sorted(set(policy.PERMISSIONS) - set(role_map.LABELS))
    assert not missing, f"Add a plain-English label in core/role_map.py AREAS for: {missing}"
    assert not sorted(set(role_map.LABELS) - set(policy.PERMISSIONS)), "label for a removed action"
    flat = [a for _, rows in role_map.AREAS for a in rows]
    assert len(flat) == len(set(flat)), "an action is listed in two areas"
    assert all(label.strip() for label in role_map.LABELS.values())


def test_every_policy_role_group_is_a_column_or_deliberately_absent():
    used = set().union(*policy.PERMISSIONS.values())
    assert used <= {c.key for c in role_map.ROLE_COLUMNS}


def test_the_map_reads_the_permission_table(monkeypatch):
    data = role_map.build(thresholds={})
    assert data["row_count"] == len(policy.PERMISSIONS)
    assert _cell(data, "invoice.approve", policy.BOARD)["ok"]
    assert not _cell(data, "invoice.approve", policy.MANAGER)["ok"]
    # Change the table: the map changes with it.
    monkeypatch.setitem(
        policy.PERMISSIONS, "invoice.approve", frozenset({policy.BOARD, policy.MANAGER})
    )
    assert _cell(role_map.build(thresholds={}), "invoice.approve", policy.MANAGER)["ok"]


def test_a_new_policy_action_shows_up_even_before_it_is_labelled(monkeypatch):
    monkeypatch.setitem(policy.PERMISSIONS, "zz.brand_new", frozenset({policy.AUDITOR}))
    data = role_map.build(thresholds={})
    assert _cell(data, "zz.brand_new", policy.AUDITOR)["ok"]
    assert not _cell(data, "zz.brand_new", policy.BOARD)["ok"]
    assert any(a["name"] == "Not yet labelled" for a in data["areas"])
    assert "zz.brand_new" not in role_map.LABELS  # and test_every_policy_action_has_a_label fails


def test_filters_by_role_area_and_search():
    board = role_map.build(role=policy.BOARD, thresholds={})
    assert all(
        _cell(board, row["action"], policy.BOARD)["ok"] for a in board["areas"] for row in a["rows"]
    )
    assert 0 < board["row_count"] < len(policy.PERMISSIONS)
    one = role_map.build(area="Violations", thresholds={})
    assert [a["name"] for a in one["areas"]] == ["Violations"]
    found = role_map.build(query="invoice", thresholds={})
    assert found["row_count"] and all(
        "invoice" in row["label"].lower() or "invoice" in row["action"]
        for a in found["areas"]
        for row in a["rows"]
    )
    assert role_map.build(role="nonsense", thresholds={})["role"] == ""


def test_the_simplified_map_shows_resident_columns_and_no_staff_only_action():
    data = role_map.build(resident_only=True, thresholds={})
    assert {c.key for c in data["columns"]} == set(role_map.RESIDENT_ROLES)
    shown = {row["action"] for a in data["areas"] for row in a["rows"]}
    for action, groups in policy.PERMISSIONS.items():
        assert (action in shown) == bool(groups & set(role_map.RESIDENT_ROLES)), action
    assert "invoice.approve" not in shown and "system.manage_keys" not in shown


# --- The extra rules ----------------------------------------------------------------------


def test_extra_rule_tables_point_at_real_actions():
    for table in (
        role_map.OWN_MATTER_ACTIONS,
        role_map.PREVIOUS_STEP,
        role_map.THRESHOLD_RULES,
        role_map.ALWAYS_SECOND,
        role_map.FRESH_MFA_ACTIONS,
    ):
        assert set(table) <= set(policy.PERMISSIONS), set(table) - set(policy.PERMISSIONS)
    for action in role_map.OWN_MATTER_ACTIONS:
        assert conflicts.staff_permission(action), f"{action} is not a staff-only action"


def test_threshold_rules_exist_and_the_current_value_is_shown():
    from community.rules import REGISTRY

    for key, _ in role_map.THRESHOLD_RULES.values():
        assert key in REGISTRY
    community.set_rule(key="invoice.dual_approval_cents", value="250000", actor=SYSTEM)
    thresholds = role_map.current_thresholds()
    assert thresholds["invoice.dual_approval_cents"] == "$2,500.00"
    notes = role_map.notes_for("invoice.approve", policy.BOARD, thresholds)
    assert any(n.kind == "second" and "$2,500.00" in n.short for n in notes)
    assert any(n.kind == "previous" for n in notes)
    assert any(n.kind == "own" for n in role_map.notes_for("request.manage", policy.BOARD, {}))
    assert not any(n.kind == "own" for n in role_map.notes_for("request.manage", policy.OWNER, {}))
    assert [n.short for n in role_map.notes_for("system.manage_keys", policy.SYSADMIN, {})] == [
        "fresh passkey"
    ]
    assert any(
        n.kind == "readonly"
        for n in role_map.notes_for("history.view_own", policy.FORMER_OWNER, {})
    )


def test_fresh_mfa_actions_are_still_guarded_by_the_views():
    root = pathlib.Path(__file__).resolve().parents[2]
    for module in role_map.FRESH_MFA_MODULES:
        assert "fresh_mfa.required" in (root / module).read_text(), module


def test_offices_grant_nothing_extra():
    # No permission group is an office, and the page says so.
    from community.models import Office

    assert not {o.value for o in Office} & set().union(*policy.PERMISSIONS.values())
    assert "grant nothing extra" in role_map.extra_rules({})["offices"]


# --- The pages -----------------------------------------------------------------------------


@pytest.fixture
def people():
    lot = LotFactory()
    out = {
        "board": make_member(board=True),
        "owner": make_member(lots=[lot]),
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "sysadmin": make_member(roles=[Role.SYSADMIN]),
    }
    return out


def test_role_map_access_by_role(client, people):
    # One page since 0.56.0 (WT-009/WT-032): the full map for staff, the
    # simplified page for everyone else; the old address forwards.
    url = reverse("who_can_do_what")
    assert client.get(url).status_code == 302  # signed out
    for who in ("board", "manager", "auditor", "sysadmin"):
        client.force_login(people[who])
        page = client.get(url)
        assert page.status_code == 200, who
        assert b"Approve a vendor invoice" in page.content
    client.force_login(people["owner"])
    page = client.get(url)
    assert page.status_code == 200 and b"Approve a vendor invoice" not in page.content
    old = client.get(reverse("role_map") + "?role=owner")
    assert old.status_code == 302 and old["Location"] == url + "?role=owner"


def test_role_map_page_content(client, people):
    community.set_rule(key="invoice.dual_approval_cents", value="250000", actor=SYSTEM)
    client.force_login(people["board"])
    page = client.get(reverse("who_can_do_what"))
    html = page.content.decode()
    assert "grant nothing extra" in html
    assert "$2,500.00" in html and "not own home" in html
    assert "rm-phone" in html and "rm-matrix" in html
    # A role filter keeps only that role's actions; phone view is one role.
    page = client.get(reverse("who_can_do_what"), {"role": "auditor", "q": "tax"})
    assert b"See the tax worksheet and 1099 files" in page.content
    assert b"Switch optional features on and off" not in page.content
    # Bad filter values are ignored, not errors.
    assert client.get(reverse("who_can_do_what"), {"role": "x", "area": "y"}).status_code == 200


def test_simplified_page_is_for_everyone_signed_in_and_shows_no_staff_only_actions(client, people):
    url = reverse("who_can_do_what")
    assert client.get(url).status_code == 302
    for who in people:
        client.force_login(people[who])
        # Staff read the simplified page with ?view=simple (0.56.0).
        page = client.get(url, {"view": "simple"})
        assert page.status_code == 200, who
        for hidden in (
            b"Approve a vendor invoice",
            b"Enter, test and remove third-party service keys",
            b"Dispose of a vendor",
            b"Role map",
        ):
            assert hidden not in page.content, (who, hidden)
        assert b"Pay your account online" in page.content
