"""D168 (owner, 2026-12-01): a fresh passkey or authenticator check ONLY
for destructive or security-root actions, on one clock (the security
level's window). The registry test reads the code: adding or removing a
check without updating ``core.fresh_mfa.REGISTRY`` (and "Who can do what")
fails here. Then the checks that were removed stay removed, the ones that
were added (direct nomination and seat approvals, sign-in resets, record
disposals) refuse without a fresh check, second-person rules and the audit
are unchanged."""

from __future__ import annotations

import ast
import inspect
import pathlib
import time
from types import SimpleNamespace

import pytest
from django.urls import reverse

from accounts import mfa_reset
from accounts.models import MfaReset, VerificationMethod
from audit.models import AuditEvent
from community import services as community
from community.models import (
    BoardSeat,
    BoardSeatNomination,
    Person,
    Role,
    RoleAssignment,
)
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core import fresh_mfa, role_map, setup_mode
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path (the rows pinned below); the
    owner's starting values (D181 addendum) are tested in
    core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "accounts.mfa_reset")


ROOT = pathlib.Path(__file__).resolve().parents[2]
CHECKS = {"is_fresh", "required", "ask", "require"}
SKIP = {".venv", "node_modules", "tests", "migrations", "simulation"}


def _scan() -> set[str]:
    """Every "module:function" whose code asks fresh_mfa whether the check is
    fresh (``is_fresh``), requires it (``required``, ``require``) or sends
    the person to it (``ask``)."""
    found: set[str] = set()
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT)
        if any(p in SKIP for p in rel.parts) or rel.as_posix() == "core/fresh_mfa.py":
            continue
        tree = ast.parse(path.read_text())
        module = ".".join(rel.with_suffix("").parts)

        def visit(node, name):
            for child in ast.iter_child_nodes(node):
                here = name
                if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                    here = child.name if name is None else name
                if (
                    isinstance(child, ast.Attribute)
                    and child.attr in CHECKS
                    and isinstance(child.value, ast.Name)
                    and child.value.id == "fresh_mfa"
                ):
                    found.add(f"{module}:{here}")  # noqa: B023 (read at once)
                visit(child, here)

        visit(tree, None)
    return found


def test_the_registry_lists_every_fresh_check_in_the_code():
    found = _scan()
    listed = set(fresh_mfa.REGISTRY) | set(fresh_mfa.DISPLAY_ONLY)
    assert not found - listed, f"fresh checks not in core.fresh_mfa.REGISTRY: {found - listed}"
    assert not listed - found, f"listed but no longer in the code: {listed - found}"
    assert not set(fresh_mfa.REGISTRY) & set(fresh_mfa.DISPLAY_ONLY)


# The policy actions "Who can do what" marks "fresh passkey". Changing this
# set is a decision (D168): update docs/decisions.md and the registry too.
FRESH_ACTIONS = {
    "system.manage_keys",
    "system.approve_keys",
    "system.run_task",
    "records_retention.manage",
    "vendor.w9_dispose",
    "security.change_level",
    "setup_mode.reenter",
    "role.sysadmin.nominate",
    "role.sysadmin.approve",
    "seat.manage",
    "office.manage",
    "role.arc_reviewer.manage",
    "role.auditor.manage",
    "role.manager.manage",
    "mfa_reset.start",
    "mfa_reset.approve",
    "account_recovery.shorten_propose",
    "account_recovery.shorten_approve",
    "new_method.confirm",
    "features.manage",
    # D170 and EXP-001 (owner 2026-12-02).
    "board_permissions.change",
    "community.manage_rules",
    # D-MERGE (owner 2026-12-02): merging people records.
    "person.merge",
    # D-SUSPEND (owner 2026-12-03): suspending, confirming, lifting and removing a login.
    "login.suspend",
    "login.suspend_confirm",
    "login.lift",
    "login.remove_propose",
    "login.remove_approve",
    # D-CONFIG (owner 2026-12-03): exporting and importing the configuration.
    "config.export",
    "config.import",
    # The association inbox (0.70.0, owner 2026-12-03): purging stored originals.
    "inbox.purge",
    "inbox.purge_approve",
    # Saving an address from the Inbox: core.delayed agreement (agree_needs_fresh).
    "inbox.save_address_approve",
    # D-LIVE (owner 2026-12-04): I'm here at a live board meeting.
    "meeting.check_in",
    # D-INBOX-ADDRESS (owner 2026-12-04): saving it alone, with a fresh check.
    "inbox.save_address_propose",
    # D178 (owner 2026-12-08): opening mail with the held messages reviewed.
    "mail_hold.open",
}


def test_who_can_do_what_lists_exactly_the_fresh_checked_actions():
    from core import policy

    assert set(role_map.FRESH_MFA_ACTIONS) == FRESH_ACTIONS
    assert set(policy.PERMISSIONS) >= FRESH_ACTIONS
    rules = role_map.extra_rules({})
    assert len(rules["fresh"]) == len(FRESH_ACTIONS) + len(role_map.FRESH_MFA_SELF)
    assert rules["fresh_window"] == "15 minutes"  # Medium, the default level
    # Ordinary approvals carry no fresh note.
    for action in ("invoice.approve", "disbursement.approve", "agenda.decide", "payments.pay"):
        assert not [n for n in role_map.notes_for(action, policy.BOARD, {}) if n.kind == "fresh"]


def test_records_disposal_wording_follows_the_level(high_security_level):
    from core import policy

    notes = role_map.notes_for("records_retention.manage", policy.BOARD, {})
    assert any("two board members" in n.long.lower() for n in notes if n.kind == "second")


def test_records_disposal_wording_at_medium():
    from core import policy

    notes = role_map.notes_for("records_retention.manage", policy.BOARD, {})
    (note,) = [n for n in notes if n.kind == "second"]
    assert "one board member" in note.long.lower() and "7 days' notice" in note.long
    assert note.short == "7-day notice"


def test_one_clock_no_sensitive_cap_left():
    for fn in (fresh_mfa.is_fresh, fresh_mfa.window_seconds, setup_mode.may_act_alone):
        assert "sensitive" not in inspect.signature(fn).parameters, fn
    assert not hasattr(fresh_mfa, "SENSITIVE_MAX_SECONDS")


def test_no_password_re_authentication_left():
    """Only allauth's own MFA re-check for viewing recovery codes remains (the
    adapter only mentions allauth's hook)."""
    users = set()
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT)
        if any(p in SKIP for p in rel.parts):
            continue
        if "reauthentication_required" in path.read_text():
            users.add(rel.as_posix())
    assert users == {"accounts/recovery_codes.py", "accounts/adapter.py"}
    assert (
        'reauthentication_required(app="allauth.mfa")'
        in (ROOT / "accounts/recovery_codes.py").read_text()
    )


def test_messages_name_the_actual_window(b1):
    from core.policy import SYSTEM

    # Above the preset needs a second board member (EXP-001); trusted code sets it.
    community.set_rule(
        key="security.confirm_window_minutes", value="20", citation="R", actor=SYSTEM
    )
    assert "20 minutes" in fresh_mfa.confirm_words()
    community.set_rule(key="security.confirm_window_minutes", value="1", citation="R", actor=b1)
    assert "1 minute)" in fresh_mfa.confirm_words()


# --- Helpers ------------------------------------------------------------------------------


def _req(user, *, age=0, fresh=True):
    entries = (
        [{"method": "mfa", "type": "totp", "at": time.time() - age, "reauthenticated": True}]
        if fresh
        else []
    )
    return SimpleNamespace(user=user, session={fresh_mfa.SESSION_KEY: entries}, META={}, path="/")


def _fresh_client(client):
    session = client.session
    session[fresh_mfa.SESSION_KEY] = [{"method": "mfa", "type": "totp", "at": time.time()}]
    session.save()


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


@pytest.fixture
def b1():
    return make_member(board=True)


@pytest.fixture
def b2():
    return make_member(board=True)


@pytest.fixture
def seats_need_two(settings, b1, b2):
    settings.BOARD_SEAT_SECOND_APPROVAL = True


# --- Added: granting sysadmin, a seat, an office or a role --------------------------------


def test_direct_sysadmin_approval_asks_for_a_fresh_check(client, b1, b2):
    nomination = community.nominate_sysadmin(person=PersonFactory(), actor=b1)
    client.force_login(b2)
    url = reverse("nomination_decide", args=[nomination.pk, "approve"])
    response = client.post(url)
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    assert not RoleAssignment.objects.unscoped("t").filter(role=Role.SYSADMIN).exists()
    # The service asks too, whatever the route.
    with pytest.raises(community.CommunityError, match="passkey or authenticator"):
        community.approve_sysadmin(nomination, actor=b2, request=_req(b2, fresh=False))
    _fresh_client(client)
    client.post(url)
    assert RoleAssignment.objects.unscoped("t").filter(role=Role.SYSADMIN).exists()
    assert AuditEvent.objects.filter(action="role.sysadmin_approved").exists()
    # Declining never asks.
    other = community.nominate_sysadmin(person=PersonFactory(), actor=b1)
    client.force_login(b2)
    client.post(reverse("nomination_decide", args=[other.pk, "decline"]))
    other.refresh_from_db()
    assert other.outcome == "declined"


def test_direct_board_seat_approval_asks_for_a_fresh_check(client, seats_need_two, b1, b2):
    kind, nomination = community.propose_board_seat(
        person=PersonFactory(), seat_type="owner_elected", term_start=days_ago(1), actor=b1
    )
    assert kind == "proposed"
    client.force_login(b2)
    url = reverse("seat_nomination_decide", args=[nomination.pk, "approve"])
    response = client.post(url)
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    assert not BoardSeatNomination.objects.unscoped("t").get(pk=nomination.pk).outcome
    with pytest.raises(community.CommunityError, match="passkey or authenticator"):
        community.decide_seat_nomination(
            nomination, approve=True, actor=b2, request=_req(b2, fresh=False)
        )
    _fresh_client(client)
    client.post(url)
    assert BoardSeatNomination.objects.unscoped("t").get(pk=nomination.pk).outcome == "approved"
    assert AuditEvent.objects.filter(action="seat.proposal_decided").exists()


def test_the_decisions_page_asks_only_for_the_sensitive_kinds(client, seats_need_two, b1, b2):
    from core import batch_decisions

    _, nomination = community.propose_board_seat(
        person=PersonFactory(), seat_type="owner_elected", term_start=days_ago(1), actor=b1
    )
    out = batch_decisions.record_all(
        [batch_decisions.Decision("seat_nomination", nomination.pk, "approve")],
        actor=b2,
        request=_req(b2, fresh=False),
    )
    assert not out[0].ok and "passkey or authenticator" in out[0].message
    out = batch_decisions.record_all(
        [batch_decisions.Decision("seat_nomination", nomination.pk, "approve")],
        actor=b2,
        request=_req(b2),
    )
    assert (
        out[0].ok
        and BoardSeat.objects.unscoped("t").filter(person_id=nomination.person_id).exists()
    )


def test_seats_offices_and_roles_ask_on_every_route(client, b1):
    person = PersonFactory()
    stale = _req(b1, fresh=False)
    with pytest.raises(community.CommunityError, match="passkey or authenticator"):
        community.grant_role(person=person, role=Role.AUDITOR, actor=b1, request=stale)
    with pytest.raises(community.CommunityError, match="passkey or authenticator"):
        community.propose_board_seat(
            person=person,
            seat_type="owner_elected",
            term_start=days_ago(1),
            actor=b1,
            request=stale,
        )
    with pytest.raises(community.CommunityError, match="passkey or authenticator"):
        community.nominate_sysadmin(person=person, actor=b1, request=stale)
    assert not RoleAssignment.objects.unscoped("t").filter(person=person).exists()
    # The person page asks before the form is used.
    client.force_login(b1)
    response = client.post(
        reverse("person_add_role", args=[person.pk]),
        {"role": Role.AUDITOR, "start_date": days_ago(0).isoformat()},
    )
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    assert not RoleAssignment.objects.unscoped("t").filter(person=person).exists()
    # Fresh: granted, audited, the board told as before.
    community.grant_role(person=person, role=Role.AUDITOR, actor=b1, request=_req(b1))
    assert RoleAssignment.objects.unscoped("t").filter(person=person, role=Role.AUDITOR).exists()
    assert AuditEvent.objects.filter(action="role.granted").exists()


def test_an_owners_election_seat_never_asks(b1):
    kind, seat = community.propose_board_seat(
        person=PersonFactory(),
        seat_type="owner_elected",
        term_start=days_ago(1),
        actor=b1,
        request=_req(b1, fresh=False),
        elected=True,
    )
    assert kind == "recorded" and seat.pk


# --- Added: resetting someone's sign-in methods ------------------------------------------


def test_mfa_reset_start_and_approve_ask_for_a_fresh_check(client, b1, b2):
    owner = make_member(lots=[LotFactory()])
    with pytest.raises(mfa_reset.MfaResetError, match="passkey or authenticator"):
        mfa_reset.start_reset(
            subject=owner,
            verification_method=VerificationMethod.IN_PERSON,
            actor=b1,
            request=_req(b1, fresh=False),
        )
    assert not MfaReset.objects.unscoped("t").exists()
    client.force_login(b1)
    url = reverse("reset_start", args=[_person(owner).pk])
    response = client.post(url, {"verification_method": VerificationMethod.IN_PERSON})
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    assert not MfaReset.objects.unscoped("t").exists()
    _fresh_client(client)
    client.post(url, {"verification_method": VerificationMethod.IN_PERSON})
    reset = MfaReset.objects.unscoped("t").get()
    assert AuditEvent.objects.filter(action="mfa_reset.started").exists()
    # Approving: a different board member, also fresh (the two-person rule stands).
    with pytest.raises(mfa_reset.MfaResetError, match="passkey or authenticator"):
        mfa_reset.approve_reset(reset, actor=b2, request=_req(b2, fresh=False))
    client.force_login(b2)
    response = client.post(reverse("reset_decide", args=[reset.pk, "approve"]))
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    reset.refresh_from_db()
    assert reset.approved_at is None
    with pytest.raises(mfa_reset.MfaResetError, match="different board member"):
        mfa_reset.approve_reset(reset, actor=b1, request=_req(b1))
    _fresh_client(client)
    response = client.post(reverse("reset_decide", args=[reset.pk, "approve"]))
    assert response.status_code == 200
    reset.refresh_from_db()
    assert reset.approved_by == b2


# --- Added: disposing of records ---------------------------------------------------------


def test_record_disposal_asks_for_a_fresh_check(client, b1):
    from documents import retention

    with pytest.raises(retention.RetentionError, match="passkey or authenticator"):
        retention.propose([1], reason="Schedule", actor=b1, request=_req(b1, fresh=False))
    client.force_login(b1)
    response = client.post(reverse("records_disposal_propose"), {"reason": "Schedule"})
    assert response.status_code == 302 and "reauthenticate" in response["Location"]


# --- Removed: ordinary approvals, ballots, auto-pay, routine server tasks ----------------


def test_approving_an_invoice_needs_no_fresh_check(client):
    from django.utils import timezone

    from operations import services as ops
    from operations.demo_files import attach_sample_invoice
    from operations.models import ExpenseCategory, InvoiceApproval, Vendor

    manager = make_member(roles=[Role.MANAGER])
    w = {"b2": make_member(board=True)}
    make_member(board=True)
    inv = ops.create_invoice(
        vendor=Vendor.objects.create(name="Green Lawns (demo)"),
        number="A-1",
        invoice_date=timezone.localdate(),
        amount_cents=12000,
        category=ExpenseCategory.objects.create(code="5200", name="Landscaping"),
        actor=manager,
    )
    attach_sample_invoice(inv, manager)
    w["invoice"] = ops.INVOICE.apply(inv, "submit", actor=manager)
    client.force_login(w["b2"])
    url = reverse("decisions")
    chosen = {
        f"choice_invoice_{w['invoice'].pk}": "approve",
        f"seen_invoice_{w['invoice'].pk}": str(w["invoice"].category_id),
    }
    client.post(url, {"action": "review", **chosen})
    response = client.post(
        url, {"action": "confirm", "reviewed_list": client.session["decisions_batch"]["id"]}
    )
    assert "reauthenticate" not in response["Location"]
    assert InvoiceApproval.objects.filter(invoice=w["invoice"], approver=w["b2"]).exists()
    assert AuditEvent.objects.filter(action="decisions.batch_submitted").exists()


def test_routine_server_tasks_need_no_fresh_check(client):
    from core import browser_ops
    from core.models import HostTask

    admin = make_member(roles=[Role.SYSADMIN])
    client.force_login(admin)  # signed in, no fresh check
    for name in ("backup_now", "dr_test", "server_reboot", "file_store", "test_copy"):
        response = client.get(reverse(name))
        assert response.status_code == 200, name
    routine = {
        HostTask.Kind.BACKUP,
        HostTask.Kind.DR_TEST,
        HostTask.Kind.REBOOT_SERVER,
        HostTask.Kind.FILES_TO_R2,
        HostTask.Kind.FILES_TO_LOCAL,
        HostTask.Kind.TUNNEL_ORPHANS,
        HostTask.Kind.SEND_TEST_COPY,
        HostTask.Kind.REFRESH_TEST_COPY,
        HostTask.Kind.REPAIR_AGENT,
        HostTask.Kind.REPAIR_HEALTH_TIMER,
    }
    for kind, spec in browser_ops.GUARDED.items():
        assert spec.fresh == (kind not in routine), kind


def test_the_portal_restart_needs_no_re_authentication(client):
    admin = make_member(roles=[Role.SYSADMIN])
    client.force_login(admin)
    response = client.get(reverse("system_restart"))
    assert response.status_code == 200


def test_restoring_a_backup_and_server_secrets_still_ask(client):
    admin = make_member(roles=[Role.SYSADMIN])
    client.force_login(admin)
    for url in (
        reverse("backup_restore"),
        reverse("recovery_kit"),
        reverse("server_secret", args=["rotate_secret_key"]),
    ):
        response = client.get(url)
        assert response.status_code == 302 and "reauthenticate" in response["Location"], url
