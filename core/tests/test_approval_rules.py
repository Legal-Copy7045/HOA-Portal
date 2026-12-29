"""Approval rules (owner 2026-12-08, D181): one registry of every action that
needs more than one person, each with its own settings, read by every
enforcement site; changed on Settings > Approval rules (board) and Server >
Approval rules (sysadmin).

What is checked here:

* the registry covers every action of the two-person inventory, and a guard
  fails when an enforcement site bypasses it;
* every default equals the behaviour before D181 at High, Medium and Low
  (the listed fixes aside);
* each setting is enforced for a representative action of each area: one
  board member, one who did not start it, two, a notice with cancel, a money
  amount, the fallbacks, the fresh check;
* who may tighten and loosen (board, sysadmin; never the manager or an
  owner), the loosening path with its notice and cancel, presets;
* own matters stay refused at every value and cannot be edited;
* the warnings, the audit rows (no personal data), the pages.
"""

from __future__ import annotations

import datetime
import pathlib
import re
import time
from types import SimpleNamespace

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms.models import InboundEmailPerson
from comms.tests.test_inbox_ui import inbox_on, world  # noqa: F401 - shared fixtures
from comms.tests.test_inbox_ui import mail as inbox_mail
from community import services as community
from community.models import ContactMethod, Role
from community.rules import rule
from community.tests import test_delivery_no_login as delivery
from community.tests.factories import LotFactory, PersonFactory, make_member
from core import approval_rules as ar
from core import credentials, delayed, fresh_mfa, security_level, setup_mode
from core.models import ApprovalRuleChange, ApprovalRuleUse, DelayedAction
from core.scoping import system_access
from core.tests.ops_pages import ops_page

pytestmark = pytest.mark.django_db
ROOT = pathlib.Path(__file__).resolve().parents[2]
H, M, L = ar.HIGH, ar.MEDIUM, ar.LOW
ONE, OTHER, TWO = ar.ONE, ar.OTHER, ar.TWO


def fresh(user, age=0):
    return SimpleNamespace(
        user=user,
        session={
            fresh_mfa.SESSION_KEY: [
                {"method": "mfa", "type": "totp", "at": time.time() - age, "reauthenticated": True}
            ]
        },
        META={},
        path="/",
    )


def stale(user):
    return SimpleNamespace(user=user, session={}, META={}, path="/")


def at(level):
    if security_level.current() != level:
        security_level.set_initial(level)
    ar.forget()


@pytest.fixture
def b1():
    return make_member(board=True)


@pytest.fixture
def b2():
    return make_member(board=True)


@pytest.fixture
def b3():
    return make_member(board=True)


@pytest.fixture
def admin():
    return make_member(roles=[Role.SYSADMIN])


def set_now(key, setting, value):
    """Trusted test set-up: record a value as the system (at once)."""
    ar._record(key, setting, value, actor=None, how="test")


# --- The inventory ------------------------------------------------------------------------

# docs/reviews/two-person-inventory-2026-12-08.md: its 57 actions, each with
# the row that now governs it.
INVENTORY = {
    "Assisted MFA reset": "accounts.mfa_reset",
    "Shorten an account recovery's wait": "accounts.recovery_shorten",
    "Confirm a passkey or app added from a phone-code session": "accounts.new_method_confirm",
    "Emergency suspension of a board or staff login": "accounts.suspension_confirm",
    "Lift a board or staff suspension": "accounts.suspension_lift",
    "Remove a login for good": "accounts.login_remove",
    "Grant the sysadmin role": "community.sysadmin_grant",
    "Seat a board member outside an election": "community.board_seat",
    "Merge a person record that has a login or history": "community.person_merge",
    "Owner or account change request": "community.account_change",
    "Change the board permissions matrix": "core.board_matrix",
    "SimpleFIN or other bank-connection key change": "keys.bank_connection",
    "Change Stripe keys already in use": "keys.stripe_change",
    "Move a pinned payment account or bank login": "keys.pin_move",
    "Email, AI, seal, paper mail, SMS ... key changes": "keys.service_change",
    "Server-secret tasks": "server.guarded_task",
    "Keep fewer backups than the defaults": "server.backups_fewer",
    "Lower the security level": "security.lower",
    "Lengthen the confirm window past the level's preset": "security.window_longer",
    "Loosen a control threshold": "rules.loosen",
    "Dispose of records past retention": "records.dispose",
    "Dispose of a vendor W-9 or document past retention": "vendor.w9_dispose",
    "Approve a vendor invoice": "invoice.approve",
    "Approve a contract": "contract.approve",
    # D-SERVICE-TOPUPS: a prepaid service's bank lines booked within limits.
    "Approve a service's top-up rule and its limits": "service.topup",
    # D-AUTOMATIONS: turning an automation on, or raising what it may do.
    "Turn on an automation or raise its limits": "automation.turn_on",
    # D-ONE-APPROVER: the automations that take a second approver away.
    "Let one board member approve small things": "automation.one_approver",
    "Approve a work-order estimate": "workorder.estimate",
    "Approve a disbursement": "disbursement.approve",
    "Write, void or clear a disbursement check": None,  # own matter only (D66)
    "Approve an expense reimbursement": "reimbursement.approve",
    "Approve a capital project": "capital.approve",
    "Approve a capital-project change order": "capital.change_order",
    "Accept an insurance settlement": "insurance.settlement",
    "Two signatures on a check": "checks.two_signatures",
    "Board review of a large autopay charge": "autopay.review",
    "Close an explained Stripe difference": "stripe.difference_close",
    "Activate a vendor (onboarding)": "vendor.activate",
    "Reopen a closed month": "books.reopen",
    "Month-end close: explain a money difference": "books.close_note",
    "Change the official reporting basis": "books.basis",
    "Start the books where the historic import ends": "books.start_history",
    "Opening-balance correction": "books.opening_correction",
    "Adjusting journal entry, and its reversal": "books.adjustment",
    "Charge an association cost to an owner": "ledger.chargeback",
    "Loan between funds": "ledger.interfund",
    "Buy an investment": "ledger.investment",
    "Write off bad debt": "ledger.writeoff",
    "Manager's charge reversal or credit": "ledger.charge_reversal",
    "Payment plan": "ledger.payment_plan",
    "Capital-contribution exemption on a sale": "ledger.capital_contribution",
    "Petty cash count": "ledger.petty_cash_count",
    "Approve an owner communication": "owner_comms.approve",
    "Purge stored original emails": "inbox.purge",
    "Turn off Anonymous mode on a thread": "thread.anonymity_off",
    "Save an emailed address for a person (legacy proposals only)": "inbox.address",
    "Committee sender-name proposal": "committee.sender_name",
    "Close an owner's agenda topic with a reply": "agenda.reply",
    "Annual Board Letter interim approval": "board_letter.approve",
    "Settle a disputed phone vote": "live.dispute",
}


def test_the_registry_covers_every_inventory_action():
    assert len(INVENTORY) == 60
    for action, key in INVENTORY.items():
        if key is None:
            continue  # a pure own-matter rule: the fixed rule, not a row
        assert key in ar.REGISTRY, action
    extra = set(ar.REGISTRY) - set(INVENTORY.values())
    # Beyond the inventory: the loosening row itself and the post-recovery
    # lock the owner asked to make adjustable (2026-12-08).
    # and the 0.86.0 privacy setting (D184 follow-up).
    # and the 0.89.0 reset after one's own contact change (D193, owner 2026-12-09).
    assert extra == {
        ar.LOOSEN_KEY,
        "accounts.recovery_lock",
        "requests.household_private",
        "accounts.mfa_reset_contact",
        "server.release_preview",  # D198 (0.90.0): Use preview on a test system
        "server.auto_install",  # D-AUTOINSTALL (0.98.0, owner 2026-12-11): test systems
        # 0.90.0 (D195): the live meeting's owner vote and minutes approval.
        "live.owner_vote",
        "live.minutes_publish",
        # D-SETUPREOPEN (0.105.0, owner 2026-12-13): two board members reopen it.
        "setup_mode.reopen",
        # D-HISTORY-CLOSE (0.112.0, owner 2026-12-15): close the history in one go.
        "books.close_history",
        # D-ASSISTANT (owner 2026-12-17): a second board member turns the AI assistant on.
        "assistant.turn_on",
        # D-CONNECTOR (owner 2026-12-21): a second board member turns the Claude connector on.
        "connector.turn_on",
        # D-NOLOGIN (owner 2026-12-17): an owner's request for email or mail.
        "community.delivery_request",
        # D-REFUND-REQUEST (owner 2026-12-17): refund an online payment.
        "payments.refund_request",
        # D-PRELAUNCH (owner 2026-12-18): an announcement past the message hold.
        "owner_comms.prelaunch",
        # Go-live plan (owner 2026-12-21): G1 sign-ups, G4 opening balances, G6 resume.
        "mail_hold.signups_open",
        "ledger.opening_import",
        "payments.autopay_resume",
        # D-LETTERS (owner 2026-12-21): another board member agrees a letter's wording.
        "board_letters.agree",
        # D-SIMPLER (owner 2026-12-25): announcements apart from the legal notices.
        "owner_comms.announcement",
    }


def test_every_row_is_complete():
    for e in ar.REGISTRY.values():
        assert e.area in ar.AREAS, e.key
        assert e.name and e.guards.endswith("."), e.key
        for level in ar.LEVELS:
            assert set(e.defaults[level]) == set(e.settings), e.key
            for setting in (ar.APPROVERS, ar.APPROVERS_OVER):
                if setting in e.settings:
                    assert e.defaults[level][setting] in e.allowed, (e.key, level)
        if e.threshold_rule:
            assert ar.THRESHOLD in e.settings and ar.APPROVERS_OVER in e.settings
            assert e.threshold_rule in __import__("community.rules").rules.REGISTRY


def _code_files():
    skip = {".venv", "node_modules", "tests", "migrations", "simulation"}
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT)
        if any(p in skip for p in rel.parts):
            continue
        yield rel.as_posix(), path.read_text()


def test_every_row_is_read_by_an_enforcement_site():
    """Each key appears in code other than the registry (its RULE constant)."""
    code = "\n".join(text for rel, text in _code_files() if rel != "core/approval_rules.py")
    for key in ar.REGISTRY:
        if key == ar.LOOSEN_KEY:
            continue  # the registry's own row
        assert f'"{key}"' in code, f"no enforcement site reads {key}"


def test_a_row_offering_escalation_has_a_site_that_knows_when_it_started():
    """ "The one who started it may finish it after N days" needs the start:
    the file reading the row passes ``started_at``."""
    files = list(_code_files())
    for key, e in ar.REGISTRY.items():
        if ar.ESCALATE not in e.settings:
            continue
        readers = [t for rel, t in files if f'"{key}"' in t and rel != "core/approval_rules.py"]
        assert readers and any("started_at=" in t for t in readers), key


# The old ways of deciding who must approve: only the registry (and the two
# modules it builds on) may use them.
BYPASS = {
    r"setup_mode\.may_act_alone\(": {"core/setup_mode.py"},
    r"\bdelayed\.propose\(": {"core/approval_rules.py"},
    r"security_level\.(is_high|vendor_approvals_needed|communication_approvals_needed|"
    r"disposal_two_people|close_note_needs_agreement|credential_needs_second)\(": set(),
    r"ALWAYS_TWO": set(),
    r"PIN_CHANGE_APPROVALS\b(?! = )": set(),
    r"PIN_CHANGE_WAIT_HOURS\b(?! = )": set(),
    r"CREDENTIAL_DELAY_HOURS|DISPOSAL_DELAY_HOURS": set(),
    r"2 if threshold": set(),
}


def test_no_enforcement_site_bypasses_the_registry():
    found = []
    for rel, text in _code_files():
        for pattern, allowed in BYPASS.items():
            if rel in allowed:
                continue
            for n, line in enumerate(text.splitlines(), 1):
                if line.lstrip().startswith("#"):
                    continue
                if re.search(pattern, line):
                    found.append(f"{rel}:{n}: {line.strip()}")
    assert not found, "\n".join(found)


# Owner, 2026-12-08: "any new feature should add to this Approval Rules page."
# A service comparing the one who started something with the actor is how a
# second person is required: such a module must read its approval rule. The
# exceptions below are not elevations (pages only show buttons; the others
# are access to one's own records or "only the requester may cancel").
STARTER = re.compile(
    r"(proposed_by|requested_by|entered_by|recorded_by|started_by|nominated_by|prepared_by|"
    r"submitted_by|drafted_by|sent_for_approval_by|created_by|custodian)_id\s*(==|!=)\s*"
    r"(actor|getattr\(actor|_user\(actor\)|user\b)"
)
NOT_ELEVATIONS = {
    "community/reservations.py": "who may see their own booking request",
    "comms/threads.py": "a tenant reads their own request's thread",
    "comms/inbox_documents.py": "says who else has an email's form open",
    "documents/add_document.py": "a person goes on with their own open copy of an email's file",
    "core/recovery_kit.py": "only the sysadmin who asked downloads the kit",
    "core/background.py": "a person sees their own background run",
    "core/decisions.py": "Decisions waiting lists items (the services decide)",
    "core/my_items.py": "My items lists items (the services decide)",
    # 0.90.0 review E-3: "Not present" (a reversing record of a QR check-in)
    # and walk-ins are the meeting chair's ordinary duty, no second person.
    "governance/checkin.py": "the chair marks a check-in not present or adds a walk-in",
    # Taking a request back is the asker's own; reversing is any board member's.
    "ledger/bankfeeds/reversal.py": "who asked for a reversal may take the request back",
    # Approving goes through reimbursements.py, which reads its approval rule.
    "operations/claim_requests.py": "only the one who asked may take the request back",
}


def _is_page(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    return name == "views.py" or name.endswith("_views.py") or "/views_" in rel


def test_a_new_elevation_must_read_its_approval_rule():
    """Fails naming the file when a service adds a "someone other than the
    one who started it" check without reading ``core.approval_rules``."""
    offenders = []
    for rel, text in _code_files():
        if rel == "core/approval_rules.py" or _is_page(rel) or rel in NOT_ELEVATIONS:
            continue
        if STARTER.search(text) and "approval_rules" not in text:
            offenders.append(rel)
    assert not offenders, (
        "These modules require a second person without an approval rule (add a row to "
        f"core/approval_rules.py and read it; docs/claude/security.md): {offenders}"
    )


def test_every_approval_amount_is_a_row():
    """A new governing rule that sets an amount needing more approvals must
    be a row's ``threshold_rule`` (and so on the page)."""
    from community.rules import REGISTRY as RULES

    pattern = re.compile(r"(approval|approvals|signatures|review)_cents$")
    amounts = {k for k in RULES if pattern.search(k)}
    rows = {e.threshold_rule for e in ar.REGISTRY.values() if e.threshold_rule}
    assert amounts <= rows, f"approval amounts without a row: {sorted(amounts - rows)}"


def test_every_row_has_a_persona_walk_variant():
    import yaml

    data = yaml.safe_load((ROOT / "regression" / "approval_rules_variants.yaml").read_text())
    variants = data["variants"]
    assert set(variants) == set(ar.REGISTRY)
    for key, v in variants.items():
        assert v["persona"] in ("board member", "sysadmin") and v["variant"].strip(), key
        assert ar.REGISTRY[key].name in v["variant"], key


def test_every_row_is_on_the_page_with_its_risk(client, b1):
    import html

    client.force_login(b1)
    page = html.unescape(client.get(reverse("approval_rules")).content.decode())
    for e in ar.REGISTRY.values():
        assert f'data-key="{e.key}"' in page, e.key
        assert e.name in page and e.guards in page, e.key


def test_every_notice_kind_names_its_rule():
    for kind, handler in delayed._handlers().items():
        assert handler.rule_key in ar.REGISTRY, kind


# --- Defaults equal the behaviour before D181 -------------------------------------------

# Transcribed from the inventory (before D181), not from the registry:
# (approvers, at-or-above-amount approvers, wait hours, setup-mode alone,
# fresh check) at (High, Medium, Low). None: no such setting.
OLD = {
    "accounts.mfa_reset": [(OTHER, None, None, True, True)] * 3,
    # D193: before 0.89.0 nothing looked at a recent contact change (one board member).
    "accounts.mfa_reset_contact": [(ONE, None, None, True, None)] * 3,
    "accounts.recovery_shorten": [(OTHER, None, None, False, True)] * 3,
    "accounts.recovery_lock": [(None, None, 24, None, None)] * 3,
    "accounts.new_method_confirm": [(OTHER, None, 24, False, True)] * 3,
    "accounts.suspension_confirm": [(OTHER, None, None, True, True)] * 3,
    "accounts.suspension_lift": [(OTHER, None, None, True, True)]
    + [(ONE, None, None, True, True)] * 2,
    "accounts.login_remove": [(OTHER, None, None, True, True)] * 3,
    "community.sysadmin_grant": [(OTHER, None, None, True, True)] * 3,
    "community.board_seat": [(OTHER, None, None, True, True)] * 3,
    "community.person_merge": [(OTHER, None, None, True, True)] * 3,
    "community.account_change": [(OTHER, None, None, False, False)] * 3,
    "core.board_matrix": [(OTHER, None, 0, True, True)] * 3,
    "keys.bank_connection": [(OTHER, None, 0, True, None)] * 3,
    "keys.stripe_change": [(OTHER, None, 0, True, None)] * 3,
    "keys.pin_move": [(TWO, None, 72, True, None)] * 3,
    "keys.service_change": [(OTHER, None, 0, True, None)] + [(ONE, None, 24, True, None)] * 2,
    "server.guarded_task": [(OTHER, None, None, True, None)] * 3,
    # D198 (0.90.0): new; one sysadmin with a fresh check, no fallbacks.
    "server.release_preview": [(ONE, None, None, None, True)] * 3,
    # D-AUTOINSTALL (0.98.0, owner 2026-12-11): one sysadmin with a fresh check.
    "server.auto_install": [(ONE, None, None, None, True)] * 3,
    "server.backups_fewer": [(OTHER, None, 48, True, True)] * 3,
    "security.lower": [(OTHER, None, 168, True, True)] * 3,
    "security.window_longer": [(OTHER, None, 168, True, True)] * 3,
    "rules.loosen": [(OTHER, None, 0, True, True)] + [(ONE, None, 24, True, True)] * 2,
    "records.dispose": [(OTHER, None, 0, True, True)] + [(ONE, None, 168, True, True)] * 2,
    "vendor.w9_dispose": [(OTHER, None, 0, True, True)] + [(ONE, None, 168, True, True)] * 2,
    "invoice.approve": [(OTHER, TWO, None, True, False)] * 3,
    # D-SERVICE-TOPUPS: a second board member approves the rule and its limits.
    "service.topup": [(OTHER, None, None, True, False)] * 3,
    # D-AUTOMATIONS: a second board member approves the automation and its limits.
    "automation.turn_on": [(OTHER, None, None, True, False)] * 3,
    # D-ONE-APPROVER: the same, with a fresh check.
    "automation.one_approver": [(OTHER, None, None, True, True)] * 3,
    "contract.approve": [(OTHER, TWO, None, True, False)] * 3,
    "workorder.estimate": [(OTHER, None, None, True, False)] * 3,
    "disbursement.approve": [(OTHER, TWO, None, True, False)] * 3,
    "reimbursement.approve": [(OTHER, TWO, None, True, False)] * 3,
    "capital.approve": [(ONE, TWO, None, True, False)] * 3,  # fixed by D181
    "capital.change_order": [(OTHER, TWO, None, True, False)] * 3,
    "insurance.settlement": [(ONE, TWO, None, True, False)] * 3,  # fixed by D181
    "checks.two_signatures": [(ONE, TWO, None, False, None)] * 3,
    "autopay.review": [(ONE, ONE, None, False, None)] * 3,
    "stripe.difference_close": [(OTHER, None, None, True, False)] * 3,
    "vendor.activate": [(TWO, None, None, True, False)] + [(OTHER, None, None, True, False)] * 2,
    "books.reopen": [(OTHER, None, None, True, False)] * 3,
    "books.close_note": [(OTHER, None, None, True, False)] + [(ONE, None, None, True, False)] * 2,
    "books.basis": [(OTHER, None, None, True, False)] * 3,
    "books.start_history": [(OTHER, None, None, True, False)] * 3,  # fresh: fixed by D181
    "books.opening_correction": [(OTHER, None, None, False, False)] * 3,
    "books.adjustment": [(OTHER, None, None, True, False)] * 3,
    "ledger.chargeback": [(OTHER, None, None, True, False)] * 3,
    "ledger.interfund": [(OTHER, None, None, True, False)] * 3,
    "ledger.investment": [(OTHER, OTHER, None, True, False)] * 3,
    "ledger.writeoff": [(OTHER, None, None, True, False)] * 3,
    "ledger.charge_reversal": [(OTHER, None, None, True, False)] * 3,
    "ledger.payment_plan": [(OTHER, None, None, True, False)] * 3,
    "ledger.capital_contribution": [(OTHER, None, None, True, False)] * 3,
    "ledger.petty_cash_count": [(OTHER, None, None, False, None)] * 3,
    "owner_comms.approve": [(TWO, None, None, True, False)]
    + [(OTHER, None, None, True, False)] * 2,
    # D-SIMPLER (owner 2026-12-25): was one row with owner_comms.approve.
    "owner_comms.announcement": [(TWO, None, None, True, False)]
    + [(OTHER, None, None, True, False)] * 2,
    "inbox.purge": [(OTHER, None, None, True, True)] + [(ONE, None, None, True, True)] * 2,
    "thread.anonymity_off": [(OTHER, None, None, True, False)]  # fresh: fixed by D181
    + [(ONE, None, None, True, False)] * 2,
    "inbox.address": [(OTHER, None, None, True, True)] * 3,
    "committee.sender_name": [(OTHER, None, None, False, False)] * 3,
    "agenda.reply": [(OTHER, None, None, False, False)] * 3,
    "board_letter.approve": [(OTHER, None, None, False, False)] * 3,
    "live.dispute": [(OTHER, None, None, False, False)] * 3,
    # 0.90.0 (D195): the board's vote and the majority are the approval; the
    # fresh check is the setting.
    "live.owner_vote": [(OTHER, None, None, False, False)] * 3,
    "live.minutes_publish": [(OTHER, None, None, False, False)] * 3,
    # D-SETUPREOPEN (0.105.0): a different board member, no fallbacks, fresh.
    "setup_mode.reopen": [(OTHER, None, None, None, True)] * 3,
    # D-HISTORY-CLOSE (0.112.0): a different board member; setup mode alone.
    "books.close_history": [(OTHER, None, None, True, True)] * 3,
    # D-ASSISTANT (owner 2026-12-17): a different board member; no fresh check.
    "assistant.turn_on": [(OTHER, None, None, True, False)] * 3,
    # D-CONNECTOR (owner 2026-12-21): the same as the help assistant.
    "connector.turn_on": [(OTHER, None, None, True, False)] * 3,
    # D-NOLOGIN (owner 2026-12-17): new; a different board member at High.
    "community.delivery_request": [(OTHER, None, None, True, True)]
    + [(ONE, None, None, True, True)] * 2,
    # New (D-REFUND-REQUEST): a different board member, as the other money rows.
    "payments.refund_request": [(OTHER, None, None, True, False)] * 3,
    # D-PRELAUNCH (owner 2026-12-18): two board members, no fallbacks; the
    # fresh check is always asked (not a setting).
    "owner_comms.prelaunch": [(TWO, None, None, None, None)] * 3,
    # Go-live plan (owner 2026-12-21), new: a different board member, fresh check.
    "mail_hold.signups_open": [(OTHER, None, None, True, True)] * 3,
    "ledger.opening_import": [(OTHER, None, None, True, True)] * 3,
    "payments.autopay_resume": [(OTHER, None, None, True, True)] * 3,
    # D-LETTERS (owner 2026-12-21): new; a different board member, setup mode alone.
    "board_letters.agree": [(OTHER, None, None, True, False)] * 3,
    ar.LOOSEN_KEY: [(OTHER, None, 168, True, True)] * 3,  # today's lowering path
    # 0.86.0 (D184 follow-up): one board member with a fresh check, the board told.
    "requests.household_private": [(ONE, None, 0, True, True)] * 3,
}
# The inventory's inconsistencies the owner asked to fix (D181), and nothing else.
FIXES = {
    ("capital.approve", ar.APPROVERS): OTHER,
    ("insurance.settlement", ar.APPROVERS): OTHER,
    ("books.start_history", ar.FRESH): True,
    ("thread.anonymity_off", ar.FRESH): True,
    # Owner 2026-12-16 (0.120.0): "the setup mode needs to allow a single board
    # member to do everything": these rows gained the setup-mode fallback.
    ("board_letter.approve", ar.FALLBACK_SETUP): True,
    ("committee.sender_name", ar.FALLBACK_SETUP): True,
    ("ledger.petty_cash_count", ar.FALLBACK_SETUP): True,
    ("community.account_change", ar.FALLBACK_SETUP): True,
    ("books.opening_correction", ar.FALLBACK_SETUP): True,
}


# The owner's starting values (2026-12-08,
# docs/reviews/approval-rules-owner-choices-2026-12-08.md), the default at
# every level; "Keep as today" rows are not listed. Transcribed from the
# owner's table, not from the registry.
START = {
    ("accounts.mfa_reset", ar.APPROVERS): ONE,  # 1
    ("accounts.mfa_reset_contact", ar.APPROVERS): ONE,  # D193 addendum, owner 2026-12-09
    ("accounts.recovery_shorten", ar.APPROVERS): ONE,  # 2
    ("accounts.login_remove", ar.APPROVERS): ONE,  # 6: + 24 h notice (D-SIMPLER)
    ("accounts.login_remove", ar.WAIT): 24,
    ("community.person_merge", ar.APPROVERS): ONE,  # 9
    ("keys.bank_connection", ar.APPROVERS): ONE,  # 12
    ("keys.stripe_change", ar.APPROVERS): ONE,  # 13
    ("keys.pin_move", ar.APPROVERS): ONE,  # 14 (the 72-hour wait kept)
    ("keys.service_change", ar.APPROVERS): ONE,  # 15 (the 24-hour notice kept)
    ("keys.service_change", ar.WAIT): 24,
    ("server.guarded_task", ar.APPROVERS): ONE,  # 16
    ("server.backups_fewer", ar.APPROVERS): ONE,  # 17: + 7-day notice
    ("server.backups_fewer", ar.WAIT): 168,
    ("security.lower", ar.APPROVERS): ONE,  # 18: + 24 h notice (D-SIMPLER)
    ("security.lower", ar.WAIT): 24,
    ("security.window_longer", ar.APPROVERS): ONE,  # 19: + 24 h notice (D-SIMPLER)
    ("security.window_longer", ar.WAIT): 24,
    # D-SIMPLER (owner 2026-12-25): one board member, small steps without a check.
    ("workorder.estimate", ar.APPROVERS): ONE,  # 25
    ("vendor.activate", ar.APPROVERS): ONE,  # 35
    ("owner_comms.announcement", ar.APPROVERS): ONE,
    # D-ASK (owner 2026-12-25): no communication needs a second approval.
    ("owner_comms.approve", ar.APPROVERS): ONE,
    ("owner_comms.prelaunch", ar.APPROVERS): ONE,
    ("board_letter.approve", ar.APPROVERS): ONE,
    ("board_letters.agree", ar.APPROVERS): ONE,
    ("community.delivery_request", ar.FRESH): False,
    ("books.reopen", ar.APPROVERS): ONE,  # 36: no notice (D-SIMPLER)
    ("books.reopen", ar.WAIT): 0,
    ("books.reopen", ar.FRESH): True,
    ("books.basis", ar.APPROVERS): ONE,  # 38: + 24 h notice (D-SIMPLER)
    ("books.basis", ar.WAIT): 24,
    ("books.basis", ar.FRESH): True,
    ("books.start_history", ar.APPROVERS): ONE,  # 39
    ("books.opening_correction", ar.APPROVERS): ONE,  # 40: + 24 h notice
    ("books.opening_correction", ar.WAIT): 24,
    ("books.opening_correction", ar.FRESH): True,
    ("ledger.interfund", ar.APPROVERS): ONE,  # 43: + 24 h notice
    ("ledger.interfund", ar.WAIT): 24,
    ("ledger.interfund", ar.FRESH): True,
    ("inbox.address", ar.APPROVERS): ONE,  # 53
    ("inbox.address", ar.FRESH): False,  # D-SIMPLER
    ("agenda.reply", ar.APPROVERS): ONE,  # 55
    ("agenda.reply", ar.FRESH): False,
    (ar.LOOSEN_KEY, ar.APPROVERS): ONE,  # loosening guarded like row 18
    (ar.LOOSEN_KEY, ar.WAIT): 24,
}
# Owner 2026-12-08 (second answer): at High the rows that touch money, keys or
# server secrets keep what applied before (two people); the starting values
# are Medium's and Low's.
HIGH_BEFORE = {
    "accounts.mfa_reset",
    "accounts.recovery_shorten",
    "community.person_merge",
    "keys.bank_connection",
    "keys.stripe_change",
    "keys.pin_move",
    "keys.service_change",
    "server.guarded_task",
    "server.backups_fewer",
    "books.reopen",
    "books.basis",
    "books.start_history",
    "books.opening_correction",
    "ledger.interfund",
    # D-SIMPLER (owner 2026-12-25)
    "workorder.estimate",
    "vendor.activate",
    "community.delivery_request",
    "owner_comms.announcement",
    # D-ASK
    "owner_comms.approve",
    "owner_comms.prelaunch",
    "board_letter.approve",
    "board_letters.agree",
}


# D-SIMPLER cut these at Medium and Low only; everything else about the row is the
# same at every level.
HIGH_KEEPS = {
    ("accounts.login_remove", ar.WAIT): 168,
    ("security.lower", ar.WAIT): 168,
    ("security.window_longer", ar.WAIT): 168,
    (ar.LOOSEN_KEY, ar.WAIT): 168,
    ("inbox.address", ar.FRESH): True,
    ("agenda.reply", ar.FRESH): True,
}


@pytest.mark.parametrize("level", ar.LEVELS)
def test_defaults_equal_the_old_behaviour(level):
    """``before`` is the behaviour before 0.87.0 (the D181 fixes aside); the
    default in force is the owner's starting value where one was chosen."""
    at(level)
    assert set(OLD) == set(ar.REGISTRY)
    i = ar.LEVELS.index(level)
    for key, rows in OLD.items():
        approvers, over, wait, setup, fresh_on = rows[i]
        e = ar.REGISTRY[key]
        got = {
            ar.APPROVERS: approvers,
            ar.APPROVERS_OVER: over,
            ar.WAIT: wait,
            ar.FALLBACK_SETUP: setup,
            ar.FRESH: fresh_on,
        }
        for setting, old in got.items():
            if old is None and (key, setting) not in START:
                assert setting not in e.settings, (key, setting)
                continue
            if old is not None:
                assert e.before[level][setting] == FIXES.get((key, setting), old), (key, setting)
            want = START.get((key, setting), FIXES.get((key, setting), old))
            if (
                level == H
                and key in HIGH_BEFORE
                and (key, setting) in START
                # A fresh check the starting value adds stays on at High.
                and (setting != ar.FRESH or START[(key, setting)] is False)
            ):
                # The High preset keeps what applied before (no notice, no
                # fresh check where there was none).
                want = FIXES.get((key, setting), old)
                if old is None:
                    want = 0 if setting == ar.WAIT else False
            if level == H and (key, setting) in HIGH_KEEPS:
                want = HIGH_KEEPS[(key, setting)]
            assert ar.value(key, setting) == want, (key, setting, level)
        assert set(e.started) == {s for k, s in START if k == key}, key
        assert (key in HIGH_BEFORE) is (H not in e.start_levels), key
        # No escalation and the community's own confirm window by default.
        if ar.ESCALATE in e.settings:
            assert ar.value(key, ar.ESCALATE) is None
        if ar.FRESH_MINUTES in e.settings:
            assert ar.value(key, ar.FRESH_MINUTES) is None


@pytest.mark.parametrize("level", ar.LEVELS)
def test_thresholds_are_the_governing_rules_as_before(level):
    at(level)
    for e in ar.REGISTRY.values():
        if e.threshold_rule:
            assert ar.threshold(e.key) == rule(e.threshold_rule), e.key


@pytest.mark.parametrize(
    ("level", "vendor", "comms", "close", "terms", "disposal_notice"),
    [
        (H, 2, 2, True, (1, 0), False),  # High keeps two people on keys (owner 2026-12-08)
        (M, 1, 1, False, (0, 24), True),
        (L, 1, 1, False, (0, 24), True),
    ],
)
def test_the_old_level_helpers_give_the_same_answers(
    level, vendor, comms, close, terms, disposal_notice, admin, b1, b2
):
    """What security_level.vendor_approvals_needed and its siblings said
    (keys and the pin move: the owner's starting values, rows 14 and 15)."""
    from operations import vendor_onboarding

    at(level)
    assert vendor_onboarding.approvals_needed() == vendor
    assert ar.approvals_needed("owner_comms.approve") == comms
    assert ar.needs_second("books.close_note") is close
    assert credentials.board_terms(credentials.BY_KEY["smtp2go"], admin)[:2] == terms
    assert ar.starter_may_approve("records.dispose") is disposal_notice
    assert ar.starter_may_approve("vendor.w9_dispose") is disposal_notice
    # Row 14: High keeps two board members; at Medium and Low "one board
    # member" means a board member approves a non-board sysadmin's move (B2).
    pin = (2, 72) if level == H else (1, 72)
    assert credentials.board_terms(credentials.BY_KEY["stripe"], admin, pin_change=True)[:2] == pin


def test_was_always_two_rows_are_the_old_floor():
    """Every ALWAYS_TWO line of D111 is a row flagged "was always two", the
    same at every level."""
    flagged = {k for k, e in ar.REGISTRY.items() if e.was_always_two}
    assert flagged >= {
        "community.sysadmin_grant",
        "community.board_seat",
        "accounts.mfa_reset",
        "accounts.recovery_shorten",
        "keys.bank_connection",
        "keys.stripe_change",
        "keys.pin_move",
        "books.reopen",
        "books.basis",
        "books.start_history",
        "books.adjustment",
        "ledger.chargeback",
        "stripe.difference_close",
        "ledger.interfund",
        "security.lower",
        "community.person_merge",
        "accounts.login_remove",
        "accounts.suspension_confirm",
        "ledger.investment",
        "server.backups_fewer",
        "accounts.recovery_lock",
    }
    for key in flagged:
        e = ar.REGISTRY[key]
        assert e.before[H] == e.before[M] == e.before[L], key


# --- Each setting enforced ----------------------------------------------------------------


def _reset(b):
    from accounts import mfa_reset
    from accounts.models import VerificationMethod

    subject = make_member()
    reset = mfa_reset.start_reset(
        subject=subject, actor=b, verification_method=VerificationMethod.IN_PERSON, request=fresh(b)
    )
    return subject, reset


def test_other_refuses_the_starter_one_lets_them(b1, b2):  # b2: not a sole board member (D177)
    """Accounts: an MFA reset. "One who did not start it" (the rule before
    the owner's starting value) refuses the starter; "one board member"
    lets them, recorded and audited."""
    from accounts import mfa_reset

    set_now("accounts.mfa_reset", ar.APPROVERS, OTHER)
    _subject, reset = _reset(b1)
    with pytest.raises(mfa_reset.MfaResetError, match="different board member"):
        mfa_reset.approve_reset(reset, actor=b1, request=fresh(b1))
    set_now("accounts.mfa_reset", ar.APPROVERS, ONE)
    code = mfa_reset.approve_reset(reset, actor=b1, request=fresh(b1))
    assert code
    use = ApprovalRuleUse.objects.get(key="accounts.mfa_reset")
    assert use.basis == "rule" and use.by == b1
    event = AuditEvent.objects.filter(action="approval_rules.completed_alone").latest("id")
    assert event.metadata["key"] == "accounts.mfa_reset" and event.metadata["basis"] == "rule"


def test_own_matter_is_refused_at_every_value(b1):
    """The fixed rule: nobody resets their own sign-in, whatever the rule."""
    from accounts import mfa_reset
    from accounts.models import VerificationMethod

    set_now("accounts.mfa_reset", ar.APPROVERS, ONE)
    with pytest.raises(mfa_reset.MfaResetError):
        mfa_reset.start_reset(
            subject=b1,
            actor=b1,
            verification_method=VerificationMethod.IN_PERSON,
            request=fresh(b1),
        )


def test_the_own_matter_rule_cannot_be_edited(b1):
    with pytest.raises(ar.ApprovalRuleError):
        ar.clean("own_matter", ar.APPROVERS, ONE)
    with pytest.raises(ar.ApprovalRuleError):
        ar.change(changes=[("own_matter", ar.APPROVERS, ONE)], actor=b1)
    assert "their own matter" in ar.OWN_MATTER and "only member" in ar.OWN_MATTER


def _invoice(cents, number, manager):
    from operations import services as ops
    from operations.demo_files import attach_sample_invoice
    from operations.models import ExpenseCategory, Vendor

    vendor, _ = Vendor.objects.get_or_create(name="Pond Pros (demo)")
    cat, _ = ExpenseCategory.objects.get_or_create(code="5100", defaults={"name": "Pond"})
    inv = ops.create_invoice(
        vendor=vendor,
        number=number,
        invoice_date=timezone.localdate(),
        amount_cents=cents,
        category=cat,
        actor=manager,
    )
    attach_sample_invoice(inv, manager)
    return ops.INVOICE.apply(inv, "submit", actor=manager)


def test_two_and_the_amount_money(b1, b2, b3):
    """Money: an invoice. Below the amount one approval; "two" below it too
    once set; a lower amount (a tightening) brings the second approval down."""
    from operations import services as ops

    manager = make_member(roles=[Role.MANAGER])
    inv = _invoice(100_000, "A-1", manager)  # Medium: $2,500 for two
    assert ops.approvals_required(inv) == 1
    set_now("invoice.approve", ar.APPROVERS, TWO)
    inv = _invoice(100_000, "A-2", manager)
    assert ops.approvals_required(inv) == 2
    assert ops.approve(inv, actor=b1).state == "pending_approval"
    assert ops.approve(inv, actor=b2).state == "approved"
    set_now("invoice.approve", ar.APPROVERS, OTHER)
    ar.change(changes=[("invoice.approve", ar.THRESHOLD, 50_000)], actor=b1)
    assert rule("invoice.dual_approval_cents") == 50_000
    assert ops.approvals_required(_invoice(60_000, "A-3", manager)) == 2


def test_one_lets_the_entrant_approve_an_invoice(b1, b2):
    from operations import services as ops

    set_now("invoice.approve", ar.APPROVERS, ONE)
    first = _invoice(10_000, "B-1", b1)
    # A vendor's first bill always needs a second person (D-SIMPLER).
    with pytest.raises(ops.OperationsError, match="first bill from this vendor"):
        ops.approve(first, actor=b1)
    assert ops.approve(first, actor=b2).state == "approved"
    inv = _invoice(10_000, "B-2", b1)
    assert ops.approve(inv, actor=b1).state == "approved"


def test_a_notice_any_board_member_may_cancel(b1, b2):
    """Security: lowering the level with the row's own notice."""
    at(H)
    set_now("security.lower", ar.APPROVERS, OTHER)
    set_now("security.lower", ar.WAIT, 48)
    _, action = security_level.change(level=L, actor=b1, request=fresh(b1))
    assert action.delay_hours == 48 and action.approvals_needed == 1
    delayed.agree(action, actor=b2, request=fresh(b2))
    st = delayed.state(action)
    assert st.state == delayed.WAITING
    assert st.effective_at - action.proposed_at >= datetime.timedelta(hours=48)
    delayed.cancel(action, actor=b2)
    assert security_level.current() == H


def test_one_and_no_wait_takes_effect_at_once(b1):
    at(H)
    set_now("security.lower", ar.APPROVERS, ONE)
    set_now("security.lower", ar.WAIT, 0)
    security_level.change(level=M, actor=b1, request=fresh(b1))
    assert security_level.current() == M


def test_the_setup_mode_fallback_can_be_switched_off(b1, b2):  # b2: not a sole board member (D177)
    from accounts import mfa_reset

    setup_mode.start(reason="fresh install")
    set_now("accounts.mfa_reset", ar.APPROVERS, OTHER)
    _subject, reset = _reset(b1)
    set_now("accounts.mfa_reset", ar.FALLBACK_SETUP, False)
    with pytest.raises(mfa_reset.MfaResetError, match="different board member"):
        mfa_reset.approve_reset(reset, actor=b1, request=fresh(b1))
    set_now("accounts.mfa_reset", ar.FALLBACK_SETUP, True)
    assert mfa_reset.approve_reset(reset, actor=b1, request=fresh(b1))


def test_escalation_after_n_days(b1, b2):  # b2: not a sole board member (D177)
    """People: a sysadmin nomination. After the row's days, the nominator
    may complete it (recorded as such)."""
    nomination = community.nominate_sysadmin(person=PersonFactory(), actor=b1, request=fresh(b1))
    set_now("community.sysadmin_grant", ar.ESCALATE, 3)
    with pytest.raises(community.CommunityError, match="different board member"):
        community.approve_sysadmin(nomination, actor=b1, request=fresh(b1))
    from core.scoping import system_access

    with system_access("test: an old nomination"):
        type(nomination).objects.filter(pk=nomination.pk).update(
            nominated_at=timezone.now() - datetime.timedelta(days=4)
        )
        nomination.refresh_from_db()
    community.approve_sysadmin(nomination, actor=b1, request=fresh(b1))
    assert ApprovalRuleUse.objects.filter(key="community.sysadmin_grant", basis="after").exists()


def test_the_fresh_check_and_its_window(b1, b2):
    """Accounts: starting an MFA reset asks for a fresh check; switched off
    it does not; a row's own window shortens it."""
    from accounts import mfa_reset
    from accounts.models import VerificationMethod

    def start(request):
        return mfa_reset.start_reset(
            subject=make_member(),
            actor=b1,
            verification_method=VerificationMethod.IN_PERSON,
            request=request,
        )

    with pytest.raises(mfa_reset.MfaResetError):
        start(stale(b1))
    set_now("accounts.mfa_reset", ar.FRESH_MINUTES, 1)
    with pytest.raises(mfa_reset.MfaResetError):
        start(fresh(b1, age=120))
    assert start(fresh(b1, age=10))
    set_now("accounts.mfa_reset", ar.FRESH, False)
    assert start(stale(b1))


def test_keys_follow_their_rows(admin, b1, b2):
    """Keys: service changes and the pin move read their rows."""
    svc = credentials.BY_KEY["smtp2go"]
    set_now("keys.service_change", ar.APPROVERS, TWO)
    assert credentials.board_terms(svc, admin)[:2] == (2, 24)  # two, and the notice too
    set_now("keys.service_change", ar.WAIT, 0)
    assert credentials.board_terms(svc, admin)[:2] == (2, 0)
    set_now("keys.service_change", ar.APPROVERS, ONE)
    set_now("keys.service_change", ar.WAIT, 0)
    assert credentials.board_terms(svc, admin)[:2] == (0, 0)
    set_now("keys.pin_move", ar.APPROVERS, TWO)
    set_now("keys.pin_move", ar.WAIT, 0)
    assert credentials.board_terms(credentials.BY_KEY["stripe"], admin, pin_change=True)[:2] == (
        2,
        0,
    )
    assert credentials.pin_words() == "2 board members"


def test_a_bank_key_change_completes_alone_like_stripe_with_nobody_else(b1):
    """The inventory's fix: no other board member with a second factor, a
    bank connection's key change completes alone, as Stripe's does."""
    from allauth.mfa.models import Authenticator

    from core.credential_checks import TestResult as Result

    set_now("keys.bank_connection", ar.APPROVERS, OTHER)  # the rule before the start value
    sysboard = make_member(board=True, roles=[Role.SYSADMIN])
    Authenticator.objects.exclude(user=sysboard).delete()
    assert credentials.rule_for(credentials.BY_KEY["stripe_fa_1"]) == credentials.BANK_RULE
    test = Result(True, "ok", "ok", "acct_TESTONLYaaaa1111")
    key = "rk_" + "test_TESTONLYd181bank0001"
    credentials.save(sysboard, "stripe_fa_1", {"STRIPE_FA_1_KEY": key}, test=test)
    change = credentials.save(
        sysboard,
        "stripe_fa_1",
        {"STRIPE_FA_1_KEY": "rk_" + "test_TESTONLYd181bank0002"},
        test=test,
        request=fresh(sysboard),
    )
    assert change.approvals_needed == 0
    # The row's "sole board member" fallback off: it waits as before.
    set_now("keys.bank_connection", ar.FALLBACK_SOLE, False)
    later = credentials.save(
        sysboard,
        "stripe_fa_1",
        {"STRIPE_FA_1_KEY": "rk_" + "test_TESTONLYd181bank0003"},
        test=test,
        request=fresh(sysboard),
    )
    assert later.approvals_needed == 1


def test_books_rows(b1, b2):
    """Books: the month-end close note follows its row."""
    at(H)
    assert ar.needs_second("books.close_note")
    set_now("books.close_note", ar.APPROVERS, ONE)
    assert not ar.needs_second("books.close_note")


def test_comms_and_vendors(b1):
    """Communications and vendors: approvals counted from the rows."""
    from operations import vendor_onboarding

    set_now("owner_comms.approve", ar.APPROVERS, TWO)
    assert ar.approvals_needed("owner_comms.approve") == 2
    set_now("vendor.activate", ar.APPROVERS, ONE)
    assert vendor_onboarding.approvals_needed() == 1
    assert ar.starter_may_approve("vendor.activate")


def test_the_recovery_lock_can_be_switched_off_with_a_warning(
    b1, b2
):  # b2: not a sole board member (D177)
    from accounts import recovery

    assert recovery.lock_hours() >= 24
    ar.change(changes=[("accounts.recovery_lock", ar.WAIT, 0)], actor=b1, request=fresh(b1))
    action = ar.pending()[0]
    # A loosening: the owner's starting value is one board member and a
    # 24-hour notice (like lowering the security level).
    assert action.approvals_needed == 0 and action.delay_hours == 24
    set_now("accounts.recovery_lock", ar.WAIT, 0)
    assert recovery.lock_hours() == 0
    row = next(r for r in ar.rows() if r.entry.key == "accounts.recovery_lock")
    assert "always two" in row.warning.lower() or "before" in row.warning


# --- Tightening, loosening, presets -----------------------------------------------------


def test_board_tightens_at_once_audited_and_told(b1, django_capture_on_commit_callbacks):
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        applied, proposal = ar.change(
            changes=[
                ("ledger.writeoff", ar.APPROVERS, OTHER),
                ("ledger.writeoff", ar.FRESH, True),
            ],
            actor=b1,
        )
    assert mail.outbox and "tightened" in mail.outbox[-1].subject.lower()
    assert proposal is None and len(applied) == 1
    assert ar.fresh_on("ledger.writeoff")
    row = ApprovalRuleChange.objects.get(key="ledger.writeoff")
    assert row.how == "tightened" and row.by == b1
    event = AuditEvent.objects.filter(action="approval_rules.changed").latest("id")
    assert set(event.metadata) == {"key", "setting", "how"}


def test_sysadmin_tightens_at_once(admin):
    ar.change(changes=[("keys.pin_move", ar.WAIT, 96)], actor=admin)
    assert ar.wait_hours("keys.pin_move") == 96


@pytest.mark.parametrize("who", ["manager", "owner", "auditor", "arc"])
def test_others_never_change_a_rule(who):
    user = (
        make_member(lots=[LotFactory()])
        if who == "owner"
        else make_member(
            roles=[
                {"manager": Role.MANAGER, "auditor": Role.AUDITOR, "arc": Role.ARC_REVIEWER}[who]
            ]
        )
    )
    with pytest.raises(PermissionDenied):
        ar.change(changes=[("ledger.writeoff", ar.FRESH, True)], actor=user)
    with pytest.raises(PermissionDenied):
        ar.apply_preset(H, actor=user)


def test_loosening_waits_for_a_second_board_member_and_the_notice(
    b1, b2, django_capture_on_commit_callbacks
):
    set_now(ar.LOOSEN_KEY, ar.APPROVERS, OTHER)  # the rule before the owner's start value
    mail.outbox.clear()
    with pytest.raises(ar.ApprovalRuleError):  # a fresh check to propose
        ar.change(changes=[("books.adjustment", ar.APPROVERS, ONE)], actor=b1, request=stale(b1))
    with django_capture_on_commit_callbacks(execute=True):
        _, proposal = ar.change(
            changes=[("books.adjustment", ar.APPROVERS, ONE)], actor=b1, request=fresh(b1)
        )
    assert proposal.kind == ar.LOOSEN_KIND and proposal.delay_hours == 24
    assert ar.value("books.adjustment", ar.APPROVERS) == OTHER  # nothing yet
    assert mail.outbox  # the board is told
    with pytest.raises(delayed.DelayedError):
        delayed.agree(proposal, actor=b1, request=fresh(b1))  # not the proposer
    with pytest.raises(delayed.DelayedError):
        delayed.agree(proposal, actor=b2, request=stale(b2))  # agreeing needs the check too
    delayed.agree(proposal, actor=b2, request=fresh(b2))
    assert ar.value("books.adjustment", ar.APPROVERS) == OTHER  # the notice runs
    delayed.apply_due(timezone.now() + datetime.timedelta(days=8))
    ar.forget()
    assert ar.value("books.adjustment", ar.APPROVERS) == ONE
    row = ApprovalRuleChange.objects.get(key="books.adjustment")
    assert row.how == "loosened" and row.delayed_id == proposal.pk


def test_any_board_member_cancels_a_loosening(b1, b2, b3):
    set_now(ar.LOOSEN_KEY, ar.APPROVERS, OTHER)
    _, proposal = ar.change(
        changes=[("books.adjustment", ar.APPROVERS, ONE)], actor=b1, request=fresh(b1)
    )
    delayed.agree(proposal, actor=b2, request=fresh(b2))
    delayed.cancel(proposal, actor=b3)
    delayed.apply_due(timezone.now() + datetime.timedelta(days=8))
    ar.forget()
    assert ar.value("books.adjustment", ar.APPROVERS) == OTHER


def test_a_tightening_cancels_a_waiting_loosening_of_it(b1, b2):
    _, proposal = ar.change(
        changes=[("server.backups_fewer", ar.WAIT, 24)], actor=b1, request=fresh(b1)
    )
    ar.change(changes=[("server.backups_fewer", ar.WAIT, 200)], actor=b2)
    assert delayed.state(proposal).state == delayed.CANCELLED


def test_a_sysadmin_loosening_always_needs_a_board_member(admin, b1, b2):
    set_now(ar.LOOSEN_KEY, ar.APPROVERS, ONE)
    set_now(ar.LOOSEN_KEY, ar.WAIT, 0)
    _, proposal = ar.change(
        changes=[("keys.pin_move", ar.WAIT, 24)], actor=admin, request=fresh(admin)
    )
    assert proposal.approvals_needed == 1
    with pytest.raises(PermissionDenied):
        delayed.agree(proposal, actor=admin, request=fresh(admin))
    delayed.agree(proposal, actor=b1, request=fresh(b1))
    ar.forget()
    assert ar.wait_hours("keys.pin_move") == 24


def test_a_sysadmins_amount_change_applies_without_a_rules_permission(admin, b1, b2):
    """CodeRabbit sweep (signin-security): an amount row a sysadmin changes
    (tightened at once, or loosened once a board member agrees) is written
    to the governing rule as the system, and the change still names them."""
    set_now(ar.LOOSEN_KEY, ar.APPROVERS, ONE)
    set_now(ar.LOOSEN_KEY, ar.WAIT, 0)
    ar.change(
        changes=[("invoice.approve", ar.THRESHOLD, 50_000)], actor=admin, request=fresh(admin)
    )
    assert rule("invoice.dual_approval_cents") == 50_000
    _, proposal = ar.change(
        changes=[("invoice.approve", ar.THRESHOLD, 400_000)], actor=admin, request=fresh(admin)
    )
    delayed.agree(proposal, actor=b1, request=fresh(b1))
    delayed.apply_due(timezone.now() + datetime.timedelta(hours=1))
    ar.forget()
    assert rule("invoice.dual_approval_cents") == 400_000
    rows = ApprovalRuleChange.objects.filter(key="invoice.approve", setting=ar.THRESHOLD)
    assert {r.by_id for r in rows} == {admin.pk}


def test_the_loosening_row_governs_itself(b1):
    """Set to one board member and no wait: a board member's loosening takes
    effect at once."""
    set_now(ar.LOOSEN_KEY, ar.APPROVERS, ONE)
    set_now(ar.LOOSEN_KEY, ar.WAIT, 0)
    ar.change(changes=[("books.adjustment", ar.APPROVERS, ONE)], actor=b1, request=fresh(b1))
    ar.forget()
    assert ar.value("books.adjustment", ar.APPROVERS) == ONE


def test_in_setup_mode_one_board_member_loosens_alone(b1):
    setup_mode.start(reason="fresh install")
    ar.change(changes=[("books.adjustment", ar.APPROVERS, ONE)], actor=b1, request=fresh(b1))
    ar.forget()
    assert ar.value("books.adjustment", ar.APPROVERS) == ONE


def test_only_one_loosening_of_a_setting_waits(b1, b2):  # b2: not a sole board member (D177)
    ar.change(changes=[("books.adjustment", ar.APPROVERS, ONE)], actor=b1, request=fresh(b1))
    with pytest.raises(ar.ApprovalRuleError, match="already waiting"):
        ar.change(changes=[("books.adjustment", ar.APPROVERS, ONE)], actor=b1, request=fresh(b1))


def test_presets_tighten_at_once_and_propose_the_rest(b1, b2):
    at(M)
    applied, proposal = ar.apply_preset(H, actor=b1, request=fresh(b1))
    assert applied and proposal is None
    ar.forget()
    assert ar.value("vendor.activate", ar.APPROVERS) == TWO
    assert rule("invoice.dual_approval_cents") == 50_000
    applied, proposal = ar.apply_preset(L, actor=b1, request=fresh(b1))
    assert proposal is not None and proposal.kind == ar.LOOSEN_KIND
    assert ar.value("vendor.activate", ar.APPROVERS) == TWO  # waiting
    with pytest.raises(ar.ApprovalRuleError):
        ar.apply_preset("none", actor=b1)


def test_a_loosening_from_community_settings_goes_the_same_way(
    b1, b2
):  # b2: not a sole board member (D177)
    """An approval amount raised on Community settings is a loosening of
    its approval rule (D181)."""
    out = community.set_rule(
        key="invoice.dual_approval_cents",
        value="900000",
        citation="Resolution 9",
        actor=b1,
        request=fresh(b1),
    )
    assert isinstance(out, DelayedAction) and out.kind == ar.LOOSEN_KIND
    assert rule("invoice.dual_approval_cents") == 250_000


def test_records_are_append_only(b1):
    from core.append_only import AppendOnlyError

    ar.change(changes=[("ledger.writeoff", ar.FRESH, True)], actor=b1)
    row = ApprovalRuleChange.objects.get()
    with pytest.raises(AppendOnlyError):
        row.save()
    with pytest.raises(AppendOnlyError):
        row.delete()


# --- Warnings and the page ---------------------------------------------------------------


def test_warnings_below_the_old_floor_and_the_preset(b1):
    set_now("books.reopen", ar.APPROVERS, ONE)
    before = ar.summary()["looser"]  # the owner's starting values below former floors
    set_now("invoice.approve", ar.APPROVERS, ONE)
    rows = {r.entry.key: r for r in ar.rows()}
    assert "always two" in rows["books.reopen"].warning
    assert rows["books.reopen"].settings[0].below_floor
    assert "preset" in rows["invoice.approve"].warning
    assert not rows["ledger.writeoff"].warning
    assert ar.summary()["looser"] == before + 1


@pytest.mark.parametrize(
    ("who", "status"),
    [("board", 200), ("sysadmin", 200), ("manager", 403), ("owner", 403), ("auditor", 403)],
)
def test_the_pages(client, who, status):
    user = {
        "board": lambda: make_member(board=True),
        "sysadmin": lambda: make_member(roles=[Role.SYSADMIN]),
        "manager": lambda: make_member(roles=[Role.MANAGER]),
        "owner": lambda: make_member(lots=[LotFactory()]),
        "auditor": lambda: make_member(roles=[Role.AUDITOR]),
    }[who]()
    client.force_login(user)
    for name in ("approval_rules", "server_approval_rules"):
        response = client.get(reverse(name))
        assert response.status_code == status, name
        if status == 200:
            page = response.content.decode()
            assert 'data-testid="approval-rules-fixed"' in page
            assert page.count('data-testid="approval-rule"') == len(ar.REGISTRY)
            assert "Was always two" in page
        post = client.post(reverse(name), {"key": "ledger.writeoff", "has__x": "1"})
        assert post.status_code in ((302,) if status == 200 else (403,)), name


def test_tightening_on_the_page(client, b1):
    client.force_login(b1)
    field = "s__ledger.writeoff__fresh"
    response = client.post(
        reverse("approval_rules"), {"key": "ledger.writeoff", f"has__{field}": "1", field: "on"}
    )
    assert response.status_code == 302
    assert ar.fresh_on("ledger.writeoff")


def test_an_amount_typed_in_dollars(client, b1):
    client.force_login(b1)
    field = "s__invoice.approve__threshold"
    client.post(reverse("approval_rules"), {"key": "invoice.approve", field: "1,500"})
    assert rule("invoice.dual_approval_cents") == 150_000


def test_the_menus(client, b1, admin):
    client.force_login(b1)
    page = client.get(reverse("settings_hub")).content.decode()
    assert reverse("approval_rules") in page
    client.force_login(admin)
    page = ops_page(client, "system_status").content.decode()
    assert reverse("server_approval_rules") in page


def test_the_security_level_page_points_here(client, b1):
    client.force_login(b1)
    page = client.get(reverse("security_level")).content.decode()
    assert 'data-testid="approval-rules-summary"' in page
    assert reverse("approval_rules") in page
    assert "always-two" not in page


def test_raising_an_approval_amount_is_audited_naming_the_rule_and_the_board_member(b1):
    """0.88.0 review (advsim): Community settings' loosening of an approval
    amount went the Approval rules page's way, audited under the approval
    row only; it now also records rules.loosening_proposed with the governing
    rule's key and the proposer, as core.rule_guard does for other rules."""
    from audit.models import AuditEvent
    from community import services as community

    out = community.set_rule(
        key="invoice.dual_approval_cents", value="999900", citation="Minutes", actor=b1
    )
    assert isinstance(out, DelayedAction) and out.kind == ar.LOOSEN_KIND
    (event,) = AuditEvent.objects.filter(action="rules.loosening_proposed")
    assert event.actor_id == b1.pk
    assert event.metadata["key"] == "invoice.dual_approval_cents"
    assert event.metadata["delayed_id"] == out.pk


def test_starter_could_finish_follows_the_rule_and_its_fallbacks(monkeypatch):
    """A page offers the starter the button only when the service would let
    them finish alone (owner report 2026-12-12)."""
    from core import sole_board

    board = make_member(board=True)
    owner = make_member()
    key = "ledger.writeoff"  # "a board member other than the proposer"
    now = timezone.now()
    monkeypatch.setattr(setup_mode, "on", lambda: False)
    monkeypatch.setattr(sole_board, "applies", lambda actor: False)
    assert not ar.starter_could_finish(key, board, started_at=now)
    assert not ar.starter_could_finish(key, None, started_at=now)
    monkeypatch.setattr(setup_mode, "on", lambda: True)
    assert ar.starter_could_finish(key, board, started_at=now)
    assert not ar.starter_could_finish(key, owner, started_at=now)  # fallbacks: board only
    monkeypatch.setattr(setup_mode, "on", lambda: False)
    monkeypatch.setattr(sole_board, "applies", lambda actor: True)
    assert ar.starter_could_finish(key, board, started_at=now)
    monkeypatch.setattr(sole_board, "applies", lambda actor: False)
    monkeypatch.setattr(ar, "starter_may_approve", lambda k, amount_cents=None: True)
    assert ar.starter_could_finish(key, board, started_at=now)


def test_switching_the_assistant_on_alone_still_asks_for_the_rules_fresh_check(b1):
    """CodeRabbit sweep (core): with "assistant.turn_on" at one board member
    and a fresh check, switching it on alone needs that check too."""
    from core import features

    set_now("assistant.turn_on", ar.APPROVERS, ONE)
    set_now("assistant.turn_on", ar.FRESH, True)
    with pytest.raises(features.FreshCheckNeeded):
        features.set_feature("help_assistant", True, actor=b1, request=stale(b1))
    assert not features.enabled("help_assistant")
    features.set_feature("help_assistant", True, actor=b1, request=fresh(b1))
    assert features.enabled("help_assistant")


def test_the_features_address_asks_for_the_fresh_check_instead_of_failing(client, b1):
    """Stand-in review SIR-502: a switch posted to the Features address
    prompts for the rule's fresh check; nothing changes and no error page."""
    from core import features

    set_now("assistant.turn_on", ar.APPROVERS, ONE)
    set_now("assistant.turn_on", ar.FRESH, True)
    client.force_login(b1)
    response = client.post(
        reverse("feature_settings"), {"feature": "help_assistant", "enabled": "on"}
    )
    assert response.status_code == 302
    assert not features.enabled("help_assistant")


# Three small steps ask for no passkey check while signed in, until the board switches the
# check on for that rule (D-SIMPLER, owner 2026-12-25): closing an agenda topic with a reply,
# an owner's email or mail choice, an emailed address.


@pytest.fixture
def delivery_world(rf):
    return delivery.w.__wrapped__(rf)


def _switch_on(key):
    ar._record(key, ar.FRESH, True, actor=None, how="test")


@pytest.mark.parametrize("asked", [False, True])
def test_an_emailed_address(client, inbox_on, world, asked):  # noqa: F811
    if asked:
        _switch_on("inbox.address")
    email = inbox_mail(sender="pat.work@else.example")
    client.force_login(world["board"])
    response = client.post(
        reverse("inbox_link", args=[email.pk]),
        {"person": world["person_a"].pk, "save_address": "1"},
    )
    with system_access("t"):
        saved = ContactMethod.objects.filter(value="pat.work@else.example").exists()
    linked = InboundEmailPerson.objects.unscoped("t").filter(email=email).exists()
    assert saved is linked is not asked
    assert ("reauthenticate" in response["Location"]) is asked


@pytest.mark.parametrize("asked", [False, True])
def test_an_owners_email_or_mail_choice(delivery_world, asked):
    w = delivery_world
    if asked:
        _switch_on("community.delivery_request")
        with pytest.raises(community.StaffFreshCheckNeeded):  # the page goes to the check
            delivery._record(w, request=stale(w["board"]))
        delivery._record(w, request=fresh(w["board"]))
    else:
        delivery._record(w, request=stale(w["board"]))
    assert delivery._profile(w["casey"]).electronic_notice_consent


@pytest.mark.parametrize("asked", [False, True])
def test_closing_an_agenda_topic_with_a_reply(asked):
    from governance import agenda

    board, _other = make_member(board=True), make_member(board=True)
    owner = make_member(lots=[LotFactory()])
    req = agenda.request_topic(lot=agenda.topic_lots(owner)[0], title="Dog park", actor=owner)
    reply = agenda.propose_reply(req.agenda_item, text="Next year.", actor=board)
    if asked:
        _switch_on("agenda.reply")
        with pytest.raises(agenda.AgendaError):
            agenda.agree_reply(reply, actor=board, request=stale(board))
        agenda.agree_reply(reply, actor=board, request=fresh(board))
    else:
        agenda.agree_reply(reply, actor=board, request=stale(board))
    req.refresh_from_db()
    assert req.state == "answered"
    # Still recorded by name (and emailed to the board).
    assert ApprovalRuleUse.objects.filter(key="agenda.reply", by=board).exists()
