"""The oak_creek demo has records in every state a person can see or act on
(community/demo/states), a login for every test persona, work on each
role's My items, and a tester's guide (docs/demo-test-guide.md) that names
only people and homes the seed creates.

A new area adds a line to STATES (or CHECKS) below. The demo is seeded once
for the module and rolled back at the end, each test in its own savepoint.

Other checks of the default seed (oak_creek, no vendor document key) live here
too, at the end, so the seed is made once per worker rather than once per test
(0.86.0: each seed took 75 to 141 s on the owner's PC): from
community/tests/test_commands.py, test_demo_datasets.py,
governance/tests/test_presidents_letter.py, documents/tests/test_demo_renewals.py
and operations/tests/test_vendor_onboarding_demo.py."""

from __future__ import annotations

import io
import re
from pathlib import Path

import pytest
from django.apps import apps
from django.core.management import CommandError, call_command

from community.demo.states import PERSONAS
from core.scoping import system_access
from core.tests import clock, seeded_copy

pytestmark = pytest.mark.django_db

GUIDE = Path(__file__).resolve().parents[2] / "docs" / "demo-test-guide.md"


@pytest.fixture(scope="module")
def _seeded(django_db_setup, django_db_blocker):
    # The run's one seed, copied for this module (core/tests/seeded_copy.py), rolled back
    # at its end: the same seed_demo with SEED_DEMO_ALLOWED and no vendor key.
    out = io.StringIO()
    with django_db_blocker.unblock(), seeded_copy.demo_module(out) as ready:
        yield out.getvalue(), ready


@pytest.fixture
def seeded(_seeded):
    # After midnight, each test runs on the seed's day (core/tests/clock.py).
    summary, ready = _seeded
    with clock.at(ready):
        yield summary


# (model, field, values that must each appear at least once)
STATES = [
    (
        "arc.ArcRequest",
        "state",
        {
            "draft",
            "neighbors",
            "submitted",
            "in_review",
            "approved",
            "approved_with_conditions",
            "denied",
            "appeal",
            "appeal_decided",
            "changes_requested",
            "completed",
            "withdrawn",
        },
    ),
    ("arc.SignoffRequest", "state", {"pending", "acknowledged"}),
    (
        "compliance.Violation",
        "state",
        {"open", "noticed", "responded", "hearing", "cured", "upheld", "dismissed", "closed"},
    ),
    (
        "operations.OwnerRequest",
        "state",
        # "waiting" (the old "Ask the owner for more") can no longer be
        # reached (owner 2026-12-08): kept only for older rows.
        {"submitted", "in_progress", "resolved", "closed", "withdrawn"},
    ),
    (
        "operations.WorkOrder",
        "state",
        {"open", "assigned", "in_progress", "completed", "closed", "cancelled"},
    ),
    ("operations.Contract", "state", {"draft", "active", "discarded"}),
    (
        "operations.Invoice",
        "state",
        {"draft", "pending_approval", "approved", "paid", "rejected", "void"},
    ),
    ("operations.BillReading", "state", {"read"}),
    ("operations.BoardTask", "status", {"open", "done", "dropped"}),
    ("governance.Meeting", "status", {"scheduled", "held", "cancelled"}),
    ("governance.Meeting", "kind", {"board", "annual", "special", "executive"}),
    ("governance.Resolution", "kind", {"resolution", "policy"}),
    ("governance.ConsentRequest", "state", {"open", "adopted", "failed", "withdrawn"}),
    ("governance.Vote", "status", {"draft", "open", "closed"}),
    ("governance.Election", "state", {"nominations", "voting", "closed", "certified"}),
    ("governance.Survey", "status", {"draft", "open", "closed"}),
    (
        "governance.RecordsRequest",
        "state",
        {"submitted", "in_progress", "fulfilled", "denied", "withdrawn"},
    ),
    ("ledger.ResaleRequest", "state", {"submitted", "in_progress", "issued", "cancelled"}),
    (
        "ledger.CollectionCase",
        "state",
        {
            "open",
            "reminder_sent",
            "second_reminder",
            "final_notice",
            "payment_plan",
            "referred",
            "closed",
        },
    ),
    (
        "ledger.LedgerEntry",
        "kind",
        {"assessment", "late_fee", "other_charge", "resale_fee", "payment", "credit", "reversal"},
    ),
    ("ledger.Budget", "status", {"draft", "adopted"}),
    ("ledger.DisbursementBatch", "kind", {"refund", "surplus"}),
    ("ledger.DisbursementDecision", "decision", {"approve", "decline"}),
    ("ledger.DisbursementCheckEvent", "kind", {"cleared", "voided"}),
    ("community.AccountContact", "kind", {"authorized", "view_only", "tenant"}),
    ("community.AccountChangeRequest", "state", {"pending", "approved", "declined", "withdrawn"}),
    ("community.AccountChangeRequest", "action", {"add", "add_owner", "remove_owner"}),
    ("community.SysadminNomination", "outcome", {"", "approved", "declined"}),
    ("community.BoardSeatNomination", "outcome", {"", "declined"}),
    ("community.Reservation", "state", {"pending", "confirmed", "declined", "cancelled"}),
    ("community.RoleAssignment", "role", {"arc_reviewer", "auditor", "sysadmin", "manager"}),
    ("comms.MailingEvent", "kind", {"mailed", "discarded"}),
    ("community.VendorReview", "state", {"pending", "approved", "declined"}),
    ("community.ReviewPhoto", "state", {"pending", "approved"}),
]


def _values(label, field):
    model = apps.get_model(label)
    with system_access("demo coverage"):
        return set(model._base_manager.values_list(field, flat=True))


@pytest.mark.parametrize(
    ("label", "field", "required"), STATES, ids=[f"{s[0]}.{s[1]}" for s in STATES]
)
def test_every_state_is_seeded(seeded, label, field, required):
    missing = required - _values(label, field)
    assert not missing, f"{label}.{field} has no demo record in {sorted(missing)}"


def _deemed():
    from arc.models import Decision

    return Decision.objects.filter(deemed=True).exists()


def _invoice_waiting_for_second_approval():
    from operations.models import Invoice, InvoiceApproval

    for inv in Invoice.objects.filter(state="pending_approval"):
        if InvoiceApproval.objects.filter(invoice=inv, decision="approve").count() == 1:
            return True
    return False


def _invitations():
    from accounts.models import Invitation

    return {i.status for i in Invitation.objects.all()} >= {"pending", "expired", "revoked"}


def _mfa_resets():
    from accounts.models import MfaReset

    statuses = {r.status for r in MfaReset.objects.unscoped("t")}
    return statuses >= {"awaiting_approval", "awaiting_code", "cancelled"}


def _refund_steps():
    from ledger import disbursements
    from ledger.models import DisbursementBatch

    return {disbursements.batch_state(b).status for b in DisbursementBatch.objects.all()}


def _usps_statuses():
    from comms.models import MailPieceScan

    return {s.opcode for s in MailPieceScan.objects.all()} >= {"336", "918", "517"}


def _rsvp():
    from comms import rsvp
    from comms.models import Event
    from community.demo.states.comms import FULL_EVENT, OPEN_EVENT

    full = rsvp.counts(Event.objects.get(title=FULL_EVENT))
    free = rsvp.counts(Event.objects.get(title=OPEN_EVENT))
    return full["places_left"] == 0 and free["places_left"] > 0


def _overdue_records():
    import datetime

    from django.utils import timezone

    from governance.models import RecordsRequest

    today = timezone.localdate()
    open_ = RecordsRequest.objects.unscoped("t").filter(state__in=("submitted", "in_progress"))
    return (
        open_.filter(due_on__lt=today).exists()
        and open_.filter(due_on__gte=today, due_on__lte=today + datetime.timedelta(days=5)).exists()
    )


def _versions():
    from django.db.models import Count

    from documents.models import Document

    return Document.objects.annotate(n=Count("versions")).filter(n__gte=2).exists() and (
        Document.objects.filter(archived=True).exists()
    )


def _vote_extended():
    from community.demo.states.governance import EXTENDED_VOTE
    from governance.models import Vote

    return Vote.objects.get(title=EXTENDED_VOTE).extended_at is not None


def _payment_moved():
    from audit.models import AuditEvent

    return AuditEvent.objects.filter(action="ledger.entry_reassigned").exists()


def _statute_rules():
    """The 0.95.0 Act 115 rules in the states a tester sees (community/demo/states/statute.py):
    a session asked for and one scheduled, a recording, a Bylaws vote with its reviewer, and
    a meeting whose notice will carry the quorum fallback."""
    from community.demo.states import statute as demo
    from governance import statute_rules
    from governance.models import Election, Meeting, Vote

    asked = Election.objects.get(title=demo.SESSION_ASKED_ELECTION)
    scheduled = Election.objects.get(title=demo.SESSION_SET_ELECTION)
    held = Meeting.objects.get(title=demo.RECORDED_MEETING)
    vote = Vote.objects.get(title=demo.BYLAWS_VOTE)
    nxt = Meeting.objects.get(title=demo.NO_QUORUM_NEXT)
    return (
        statute_rules.session_required(asked)
        and statute_rules.current_session(asked) is None
        and statute_rules.current_session(scheduled) is not None
        and [r.url for r in statute_rules.recordings(held)] == [demo.RECORDING_URL]
        and vote.amends_bylaws
        and statute_rules.reviewer(vote) is not None
        and bool(statute_rules.notice_sentence(nxt))
    )


CHECKS = {
    "ARC deemed approval": _deemed,
    "invoice waiting for its second approval": _invoice_waiting_for_second_approval,
    "invitations pending, expired and revoked": _invitations,
    "sign-in resets waiting and cancelled": _mfa_resets,  # us-english: keep (stable test ID)
    "USPS scans processed, sorted and delivered": _usps_statuses,
    "an event that is full and one with room": _rsvp,
    "records requests overdue and due soon": _overdue_records,
    "documents with versions and an archived one": _versions,
    "an extended vote": _vote_extended,
    "a payment moved to another account of the home": _payment_moved,
    "the Act 115 meeting rules (0.95.0)": _statute_rules,
}


@pytest.mark.parametrize("name", list(CHECKS))
def test_special_cases_are_seeded(seeded, name):
    with system_access("demo coverage"):
        assert CHECKS[name](), name


def test_refunds_at_every_step(seeded):
    with system_access("demo coverage"):
        states = _refund_steps()
    assert states >= {"awaiting", "approved", "declined"}, states


# --- Personas ---------------------------------------------------------------------------


def test_every_persona_has_a_login_on_their_own_email_without_any_way_in(seeded):
    from accounts.auth import has_strong_authenticator
    from accounts.services import setup_again_refusal
    from community.models import Person

    with system_access("demo coverage"):
        users = _persona_users()
        assert set(users) == {p.key for p in PERSONAS}
        for key, user in users.items():
            person = Person.objects.get(user=user)
            assert user.email == person.email, key
            assert not user.has_usable_password(), key
            assert not has_strong_authenticator(user), key
            if key not in ("joint_b", "owner_late", "owner_arc"):  # resets on record
                assert setup_again_refusal(person) is None, key


def test_every_persona_is_marked_for_demo_mode_and_nothing_else_is(seeded):
    """Demo mode (D97) switches only to logins the seed marked: each persona's
    own, with its key and guide label, in the guide's order."""
    from core.models import DemoPersona

    with system_access("demo coverage"):
        users = _persona_users()
        marked = {p.key: p for p in DemoPersona.objects.all()}
    assert set(marked) == {p.key for p in PERSONAS}
    for position, persona in enumerate(PERSONAS):
        assert marked[persona.key].user_id == users[persona.key].pk, persona.key
        assert marked[persona.key].label == persona.who
        assert marked[persona.key].position == position


def _persona_users() -> dict:
    """Each persona's login, found the way the guide describes them."""
    from accounts.models import User
    from community.models import AccountContact, OfficeHolding, Ownership, RoleAssignment

    def owner(lot, index=0):
        return list(
            Ownership.objects.active()
            .filter(lot__number=lot)
            .order_by("start_date", "pk")
            .values_list("person__user", flat=True)
        )[index]

    def role(name, lot=None):
        q = RoleAssignment.objects.active().filter(role=name)
        ids = list(q.values_list("person__user", "person_id"))
        if lot is None:
            return ids[0][0]
        owners = set(
            Ownership.objects.active().filter(lot__number=lot).values_list("person_id", flat=True)
        )
        return next(u for u, p in ids if p in owners)

    def office(name):
        return OfficeHolding.objects.active().get(office=name).person.user_id

    def contact(kind):
        return AccountContact.objects.active().get(kind=kind).person.user_id

    seller = Ownership.objects.filter(lot__number=31, end_date__isnull=False).first()
    ids = {
        "president": office("president"),
        "vice_president": office("vice_president"),
        "treasurer": office("treasurer"),
        "secretary": office("secretary"),
        "director": owner(29),
        "manager": role("manager"),
        "arc_reviewer": role("arc_reviewer", 14),
        "arc_reviewer_2": role("arc_reviewer", 38),
        "auditor": role("auditor"),
        "sysadmin": role("sysadmin"),
        "owner": owner(3),
        "owner_b": owner(12),
        "joint_a": owner(7, 0),
        "joint_b": owner(7, 1),
        "owner_arc": owner(15),
        "owner_late": owner(27),
        "authorized": contact("authorized"),
        "view_only": AccountContact.objects.active()
        .filter(kind="view_only", account__lot__number=3)
        .get()
        .person.user_id,
        "tenant": contact("tenant"),
        "former_owner": seller.person.user_id,
    }
    return {k: User.objects.get(pk=v) for k, v in ids.items()}


# Roles that have work waiting on them in the demo (My items is not empty).
HAS_WORK = [
    "president",
    "vice_president",
    "treasurer",
    "secretary",
    "director",
    "manager",
    "arc_reviewer",
    "arc_reviewer_2",
    "owner",
    "owner_b",
    "joint_a",
    "owner_late",
    "authorized",
]


def test_each_role_with_work_has_my_items(seeded):
    from core.my_items import items_for

    with system_access("demo coverage"):
        users = _persona_users()
    empty = [key for key in HAS_WORK if not items_for(users[key])]
    assert not empty, f"My items is empty for {empty}"


def test_own_matters_are_refused_and_the_recused_reviewer_stays_out(seeded):
    from arc.models import ArcRequest
    from arc.services import is_recused
    from community.demo.states import arc as arc_demo
    from community.demo.states import current_account
    from community.models import Lot
    from ledger import disbursements
    from ledger.models import DisbursementBatch

    with system_access("demo coverage"):
        users = _persona_users()
        porch = ArcRequest.objects.get(title=arc_demo.RECUSED_REQUEST[2])
        own_refund = DisbursementBatch.objects.get(
            kind="refund",
            lines__account=current_account(Lot.objects.get(number=5)),
            decisions__isnull=True,
        )
    assert is_recused(users["arc_reviewer"], porch)
    assert not is_recused(users["arc_reviewer_2"], porch)
    with pytest.raises(Exception, match=r"own|Own"):
        disbursements.approve(own_refund, actor=users["vice_president"])


# --- The tester's guide -----------------------------------------------------------------


def test_the_guide_names_only_seeded_people_and_homes(seeded):
    from accounts.models import User
    from community.models import Lot, Person

    text = GUIDE.read_text()
    emails = set(re.findall(r"[\w.+-]+@example\.(?:com|org|net)", text))
    addresses = set(re.findall(r"\b\d{3} (?:Fictional Meadow Lane|Imaginary Orchard Way)\b", text))
    assert emails and addresses
    with system_access("demo coverage"):
        known_emails = set(User.objects.values_list("email", flat=True)) | set(
            Person.objects.values_list("email", flat=True)
        )
        known_addresses = set(Lot.objects.values_list("street_address", flat=True))
        users = _persona_users()
    assert emails <= known_emails, sorted(emails - known_emails)
    assert addresses <= known_addresses, sorted(addresses - known_addresses)
    for key, user in users.items():
        assert user.email in text, f"the guide does not name the {key} persona ({user.email})"


def test_vendor_reviews_are_seeded_with_an_open_report_a_duplicate_and_an_edit(seeded):
    """D140: the walkthrough has reviews to moderate, a report, a business listed
    twice (to merge) and an approved review with an edit waiting."""
    from community.models import CommunityVendor, ReviewReport, VendorReview

    with system_access("demo coverage"):
        assert ReviewReport.objects.filter(decision__isnull=True).exists()
        names = set(CommunityVendor.objects.values_list("name", flat=True))
        assert {"Hartley Plumbing and Heating (fictional)", "Hartley Plumbing (fictional)"} <= names
        assert any(r.edit_waiting for r in VendorReview.objects.filter(state="approved"))


# --- Other checks of the default seed (moved here, 0.86.0) ----------------------------------


def _run(*args, **kwargs) -> str:
    out = io.StringIO()
    call_command(*args, stdout=out, **kwargs)
    return out.getvalue()


def test_seed_demo_builds_the_fictional_community(seeded, settings):
    """From community/tests/test_commands.py."""
    from accounts.models import User
    from community.models import (
        BoardSeat,
        Lot,
        OfficeHolding,
        Ownership,
        Person,
        Role,
        RoleAssignment,
    )

    settings.SEED_DEMO_ALLOWED = True
    with system_access("t"):
        assert Lot.objects.count() == 44
        assert Ownership.objects.active().filter(lot__number=7).count() == 2
        assert Ownership.objects.active().filter(lot__number=23).count() == 2
        lot31 = Ownership.objects.filter(lot__number=31)
        assert lot31.count() == 2 and lot31.active().count() == 1
        assert BoardSeat.objects.active().count() == 5
        assert OfficeHolding.objects.active().count() == 4
        assert RoleAssignment.objects.filter(role=Role.ARC_REVIEWER).count() == 2
        assert RoleAssignment.objects.filter(role=Role.AUDITOR).count() == 1
        assert all(
            e.endswith("@example.com") for e in Person.objects.values_list("email", flat=True)
        )
        # Only a few demo people get logins (authors of demo records): fictional
        # @example.com addresses with no usable password.
        demo_logins = User.objects.filter(person__isnull=False)
        assert all(u.email.endswith("@example.com") for u in demo_logins)
        assert not any(u.has_usable_password() for u in demo_logins)
    with pytest.raises(CommandError, match="already exist"):
        _run("seed_demo")


def test_seed_demo_includes_operations_and_every_page_loads(seeded, client, settings):
    """From community/tests/test_commands.py: the whole demo community renders
    on every board and owner page."""
    from django.urls import reverse

    from comms.models import Event
    from community.tests.factories import make_member
    from ledger.models import LedgerEntry
    from operations.models import Invoice, Vendor

    settings.SEED_DEMO_ALLOWED = True
    # demo states (4) + documents/demo_renewals.py (4, D72) + the D77 demo
    # vendor and reimbursement payee (ledger/demo_finance_gaps.py)
    assert Vendor.objects.count() == 10
    assert Invoice.objects.filter(state="paid").exists()
    with system_access("t"):
        assert LedgerEntry.objects.filter(kind="assessment").exists()
    with pytest.raises(CommandError, match="already exists"):
        _run("seed_demo_operations")
    client.force_login(make_member(board=True))
    for name in (
        "my_items",
        "community_settings",
        "ledger_home",
        "collections",
        "invoices",
        "work_orders",
        "vendors",
        "budgets",
        "reports",
        "arc_list",
        "violations",
        "voting",
        "resolutions",
        "records_requests",
        "announcements",
        "calendar",
        "documents",
        "resales",
        "tasks",
    ):
        assert client.get(reverse(name)).status_code == 200, name
    # Meetings live on the Calendar (D49); the old address redirects there.
    assert client.get(reverse("meetings"))["Location"] == reverse("calendar") + "?type=meetings"
    for query in ("?type=meetings", "?type=past", "?type=events"):
        assert client.get(reverse("calendar") + query).status_code == 200, query
    # The annual meeting's calendar entry is made by the meeting (not twice).
    assert Event.objects.filter(title="Annual owners' meeting (demo)").count() == 1
    assert client.get(reverse("voting") + "?status=past").status_code == 200


def test_default_is_oak_creek_and_its_output_is_unchanged(seeded):
    """From community/tests/test_demo_datasets.py (``seeded`` is the command's output)."""
    from audit.models import AuditEvent
    from community.tests.test_demo_datasets import (
        OAK_CREEK_COUNTS,
        OAK_CREEK_PEOPLE_AND_LOTS,
        _fingerprint,
    )
    from core.models import DemoSeed

    out = seeded
    assert "Demo data created: 44 lots, joint owners on lots 7 and 23" in out
    assert "Governing rules are cited 'DEMO - replace'" in out
    # Demo logins are on the Person's own email, so a setup link can be sent (D59).
    assert "Demo logins" in out and "demo001@example.com" in out
    assert _fingerprint() == (OAK_CREEK_COUNTS, OAK_CREEK_PEOPLE_AND_LOTS)
    assert DemoSeed.objects.get().dataset == "oak_creek"
    event = AuditEvent.objects.get(action="system.demo_seeded")
    assert event.metadata == {"dataset": "oak_creek"}


def test_demo_homes_have_the_houses_either_side_as_neighbors(seeded):
    """From community/tests/test_demo_datasets.py (its oak_creek case)."""
    from community.tests.test_demo_datasets import check_neighbors

    check_neighbors("120 Fictional Meadow Lane")


def test_no_personal_data_in_the_sheet_of_the_demo_community(seeded):
    """From governance/tests/test_presidents_letter.py."""
    import json

    from community.models import Lot, Person
    from governance import letter_facts
    from governance import presidents_letter as service

    year = letter_facts.latest_closed_year()
    sheet = letter_facts.build(year)
    text = json.dumps(sheet).casefold()
    with system_access("t"):
        names = [n for n in Person.objects.values_list("display_name", flat=True) if n]
        emails = [e for e in Person.objects.values_list("email", flat=True) if e]
        addresses = [a for a in Lot.objects.values_list("street_address", flat=True) if a]
    assert names and addresses
    for value in names:
        assert value.casefold() not in text, "a name"
    for value in emails:
        assert value.casefold() not in text, "an email"
    for value in addresses:
        assert value.strip().splitlines()[0].casefold() not in text, "an address"
    assert "@" not in text
    assert service.privacy_problems(sheet) == []


def test_demo_has_every_renewal_and_retention_state(seeded):
    """From documents/tests/test_demo_renewals.py (D72): every state is there
    for a walkthrough, all fictional."""
    from documents import renewals, retention
    from documents.models import DocumentDisposal, InsurancePolicy, LegalHold

    items = renewals.tracked()
    tones = {r.tone for r in items}
    assert {"danger", "warning", "success"} <= tones
    assert any(r.kind == "contract" and r.expired for r in items)  # snow: notice passed
    assert any(r.kind == "vendor" and r.expired for r in items)
    assert InsurancePolicy.objects.filter(renews__isnull=False).count() == 1
    assert renewals.overdue_count() >= 3
    p = retention.preview()
    # Ready: the 2017 statements and the pond-dredging contract (ended 8 years ago).
    assert {d.basis for d in p["ready"]} == {"date", "contract_end"}
    assert len(p["ready"]) == 2 and len(p["pending"]) == 1 and len(p["held"]) == 1
    assert DocumentDisposal.objects.count() == 1
    assert LegalHold.objects.count() == 1
    for policy in InsurancePolicy.objects.all():
        assert "(demo)" in policy.carrier


def test_without_a_key_the_demo_skips_onboarding(seeded):
    """From operations/tests/test_vendor_onboarding_demo.py: the seed above
    runs with no vendor document key."""
    from operations.models import VendorProfile

    assert not VendorProfile.objects.exists()
