"""Operations and vendors as every persona (B084, area ops/vendors).

Send Work Order to Vendor in both modes, vendor tax forms (recording and
opening W-9s, the 1099 list), community vendor reviews, background runs,
server tasks, provider tests, incidents, the unified history, the
dashboards in each mode, the board digest, owner help and My profile's
home address.

How this file is built (the owner's quality bar, 2026-12-08):

* ``OUTCOMES`` decides every persona for every function this file adds:
  allowed, refused with the exact answer (403 for a role without the
  permission, 404 for data out of scope, "away" for someone with no
  signed-in session: sent to sign in, or to finish enrolling a second
  factor), or not applicable with the reason. The allowed and refused
  scenarios are parametrized from it, and
  ``test_every_persona_is_decided_for_every_function`` keeps it complete.
* Allowed scenarios assert the outcome (records and their fields, money in
  integer cents, state, the audit row with its actor and no personal data,
  the emails by recipient with their facts, the PDFs by their content).
  Refused scenarios assert the exact answer and that nothing happened.
* Settings that change a function (the feature switches, the 1099 threshold)
  are declared in ``matrix.VARIANTS`` and walked with ``variants.cases``; a
  person's own choices (the mode, the digest frequency) are ``LOCAL_VARIANTS``,
  walked with ``@walks`` and checked by ``test_every_local_variant_state_is_walked``.
* Everyone acts through the real pages, signed in with a second factor
  (``as_``). Services are called only to set up a scene or where no page
  exists (the worker's jobs, the board's outgoing mail); each such call says
  so. Dates are relative to the world's day, never a fixed calendar date
  that could pass; data is fictional (example domains, the last four
  digits of nothing).
"""

from __future__ import annotations

import csv as _csv
import datetime
import io
from collections.abc import Callable
from unittest import mock

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from core.tests.approval_before import before_0870
from core.tests.ops_pages import ops_page
from regression.scenarios import matrix, variants
from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

BOARD = P.BOARD
# No signed-in session: no login at all, the vendor (a form link only), or a
# login that has not enrolled a second factor yet. Every page sends them away.
NO_SESSION = (
    "sole_no_login",
    "paper_no_login",
    "household_no_login",
    "unenrolled",
    "vendor",
    "anonymous",
)
SIGNED_IN = tuple(k for k in P.KEYS if k not in NO_SESSION)
# Logins on the deed of a current home.
OWNER_LOGINS = tuple(P.OWNER_LOGINS)
# Who may write a vendor review: owners, authorized contacts and tenants.
WRITERS = (*OWNER_LOGINS, "authorized", "tenant")
AWAY = "away"


# --- Decisions: every persona for every function ------------------------------------------


def _decide(
    allowed: tuple[str, ...],
    *,
    refused_404: tuple[str, ...] = (),
    refusal: str = "403",
    na: dict[str, str] | None = None,
) -> dict[str, str]:
    """allowed -> "allowed"; the rest signed in -> "refused <refusal>" (403, or
    "hidden": the page opens without the part) unless named for 404; no
    session -> "refused away"; ``na`` persona -> "n/a: reason"."""
    na = na or {}
    out = {}
    for key in P.KEYS:
        if key in na:
            out[key] = f"n/a: {na[key]}"
        elif key in allowed:
            out[key] = "allowed"
        elif key in NO_SESSION:
            out[key] = f"refused {AWAY}"
        elif key in refused_404:
            out[key] = "refused 404"
        else:
            out[key] = f"refused {refusal}"
    return out


_LANDING = dict.fromkeys(NO_SESSION, "no signed-in session: the public landing page (asserted)")

OUTCOMES: dict[str, dict[str, str]] = {
    # The board and the manager send; the auditor reads the work order (finance.view) but
    # the send and the PDF preview are workorder.manage: 403.
    "ops.work_order_send": _decide((*BOARD, "manager")),
    # Recording a received W-9 and the vendor's onboarding page: board and manager.
    "vendors.w9_record": _decide((*BOARD, "manager")),
    # The masked number and the W-9 file: the board only (the manager gets the vendor's
    # page without the number and a 403 on the file).
    "vendors.w9_view": _decide(BOARD),
    "vendors.1099_list": _decide((*BOARD, "auditor")),
    "vendors.reviews_write": _decide(WRITERS),
    # Reading approved reviews: every community member; the former owner and the
    # sysadmin have no community pages.
    "vendors.reviews_read": _decide((*WRITERS, "view_only", "manager", "auditor")),
    # Deciding a review: a board member (never their own; the manager reads the queue).
    "vendors.reviews_decide": _decide(BOARD),
    # Building the year-end package on the worker and watching its panel (books.package).
    "ops.background_runs": _decide((*BOARD, "auditor")),
    "ops.server_tasks": _decide(("sysadmin",)),
    # The board confirms the envelope and never prints (asserted in its scenario).
    "ops.emergency_sheet": _decide((*BOARD, "sysadmin")),
    "ops.failed_work": _decide((*BOARD, "sysadmin")),
    # The board reads the page and changes nothing (asserted in its scenario).
    "ops.scheduled_jobs": _decide((*BOARD, "sysadmin")),
    "ops.provider_tests": _decide(("sysadmin",)),
    # Declaring and working an incident: board and sysadmin; the auditor reads only.
    "ops.incidents": _decide((*BOARD, "sysadmin", "auditor")),
    # The sole owner's home history: the owner and those who read every home; anyone
    # else gets 404 (out of scope).
    "ops.home_history": _decide(
        (*BOARD, "manager", "auditor", "sole_owner"),
        refused_404=SIGNED_IN,
    ),
    "ops.vendor_history": _decide((*BOARD, "manager", "auditor")),
    # Two modes: board members, and the ARC reviewer (their reviews and their home).
    # Everyone else has one dashboard; asking for Board Mode adds nothing.
    "dashboards.modes": _decide((*BOARD, "arc_reviewer"), refusal="hidden", na=_LANDING),
    # Homeowner home: anyone with a current home on their account.
    "dashboards.homeowner_home": _decide(
        (*OWNER_LOGINS, "authorized", "view_only"), refusal="hidden", na=_LANDING
    ),
    "dashboards.activity": _decide(
        (*BOARD, "manager", "auditor", "arc_reviewer"), refused_404=SIGNED_IN
    ),
    # The Board emails choice: people with board or staff mail (has_board_work).
    "dashboards.board_digest": _decide(
        (*BOARD, "manager", "auditor", "sysadmin", "arc_reviewer"), refusal="hidden"
    ),
    # Getting started: everyone with a home, and the sysadmin (their own steps); the
    # manager and the auditor have no home; the former owner has no current pages.
    "help.getting_started": _decide(
        tuple(k for k in SIGNED_IN if k not in ("manager", "auditor", "former_owner"))
    ),
    "help.board_text": _decide(BOARD),
    # Ask the board: a new request for those who may raise one; a page that says what to
    # do for the others (both allowed, different outcomes).
    "help.ask_board": _decide(SIGNED_IN),
    # My profile offers the person's own homes as the mailing address: every
    # current home, a household member's household home too (D183, 0.86.0).
    "people.profile_home_address": _decide(
        (*OWNER_LOGINS, "authorized"),
        na={
            k: "no current home of theirs: no home address to offer (asserted absent)"
            for k in SIGNED_IN
            if k not in (*OWNER_LOGINS, "authorized")
        },
    ),
}
_REFUSED = {
    f: {k: d.split(" ", 1)[1] for k, d in v.items() if d.startswith("refused")}
    for f, v in OUTCOMES.items()
}


def allowed(function: str) -> list[str]:
    return [k for k, d in OUTCOMES[function].items() if d == "allowed"]


def refused(function: str) -> list[str]:
    return list(_REFUSED[function])


def not_applicable(function: str) -> list[str]:
    return [k for k, d in OUTCOMES[function].items() if d.startswith("n/a")]


def expect_refused(response, function: str, who: str) -> None:
    """The exact refusal OUTCOMES names for this persona on this function."""
    want = _REFUSED[function][who]
    if want == AWAY:
        assert response.status_code == 302, (who, response.status_code)
        location = response["Location"]
        assert location.startswith((reverse("account_login"), "/account/")), (who, location)
    else:
        assert want != "hidden", "a hidden part is asserted by its scenario, not a code"
        assert response.status_code == int(want), (who, response.status_code, want)


# --- Variants: the settings that change a function -----------------------------------------


# Settings in the suite's variants mechanism (feature switches, the 1099 threshold) are
# declared in matrix.VARIANTS and walked with variants.cases below. These two are not
# portal settings but a person's own choices, so they are walked here with ``walks``:
# the mode (presentation only, D116) and a board member's digest frequency (D133).
LOCAL_VARIANTS: dict[str, dict[str, tuple[str, ...]]] = {
    "dashboards.modes": {"mode": ("board", "home")},
    "dashboards.board_digest": {"board_email_mode": ("now", "daily", "weekly")},
}
_WALKED: set[tuple[str, str, str]] = set()


def walks(function: str, setting: str, state: str) -> Callable:
    """Marks a scenario as walking one state of a person's own choice."""
    assert state in LOCAL_VARIANTS[function][setting], (function, setting, state)
    _WALKED.add((function, setting, state))
    return lambda test: test


# --- Shared helpers and fixtures -------------------------------------------------------------


def _sys(note="persona ops"):
    from core.scoping import system_access

    return system_access(note)


def _pdf_text(data: bytes) -> str:
    from core.tests.pdftext import pdf_text

    return pdf_text(data)


def _addresses_not_of(world, who) -> list[str]:
    mine = {lot.pk for lot in world[who].lots}
    return [lot.street_address for lot in world.lots.values() if lot.pk not in mine]


def _other_board_member(who: str) -> str:
    return "secretary" if who != "secretary" else "treasurer"


def _told(effects) -> set[str]:
    """The signed-in personas an email of this step went to."""
    return {k for k in SIGNED_IN if effects.emailed(k)}


@pytest.fixture
def switch_feature(as_):
    """The president switches a feature on the board's Features page."""

    def do(key: str, on: bool) -> None:
        from core import features

        data = {"feature": key, **({"enabled": "on"} if on else {})}
        assert as_("president").post(reverse("feature_settings"), data).status_code == 302
        assert features.enabled(key) is on

    return do


# --- Work orders: Send Work Order to Vendor (work_order_send.yaml, workorders_060.yaml) -----

VENDOR_EMAIL = "jobs@fence.example"


def _work_order(world, *, lot=None, requester="sole_owner", vendor_email=VENDOR_EMAIL):
    """Set-up (services, as the request and vendor pages would): the owner reports a
    broken fence rail on their home; the manager makes it a work order with a vendor."""
    from operations import services

    manager = world.user("manager")
    vendor = services.save_vendor(
        name="Persona Fence Co (fictional)",
        contact_name="Sam Example",
        email=vendor_email,
        actor=manager,
    )
    req = services.submit_request(
        lot=lot or world[requester].lot,
        request_type="maintenance",
        subject="Broken fence rail (persona)",
        description="Two rails down along the path.",
        actor=world.user(requester),
    )
    wo = services.request_to_work_order(req, actor=manager)
    services.set_work_order_vendor(wo, vendor, actor=manager)
    return wo, vendor


@pytest.fixture
def work_order(world):
    return _work_order(world)


def _sends():
    from operations.models import WorkOrderSend

    with _sys():
        return list(WorkOrderSend.objects.order_by("id"))


def _estimate(as_, wo, *, by="manager", amount="1250.00", note="Q-2041"):
    """The manager records the vendor's quote on the work order's page."""
    from operations.demo_files import sample_pdf
    from operations.models import WorkOrderEstimate

    response = as_(by).post(
        reverse("work_order_action", args=[wo.pk, "estimate"]),
        {"amount_cents": amount, "quote": sample_pdf("fence-quote.pdf"), "note": note},
    )
    assert response.status_code == 302
    with _sys():
        return WorkOrderEstimate.objects.filter(work_order=wo).latest("id")


def _approvals():
    from operations.models import WorkOrderEstimateApproval

    with _sys():
        return list(WorkOrderEstimateApproval.objects.order_by("id"))


@pytest.mark.scenario("ops.work_order_send")
@pytest.mark.parametrize("who", allowed("ops.work_order_send"))
def test_board_member_or_manager_sends_a_request_for_quote_pdf_to_the_vendor(
    world, as_, effects, work_order, who
):
    wo, vendor = work_order
    effects.mark()
    response = as_(who).post(reverse("work_order_send", args=[wo.pk]))
    assert response.status_code == 302
    assert response["Location"] == reverse("work_order_detail", args=[wo.pk]) + "#send"
    # One email, to the vendor only; never to the homeowner.
    (message,) = effects.emails
    assert message.to == [VENDOR_EMAIL] and not message.cc and not message.bcc
    assert f"WO-{wo.pk}" in message.subject and "quote" in message.subject.lower()
    name, data, kind = message.attachments[0]
    assert (name, kind) == (f"request-for-quote-WO-{wo.pk}.pdf", "application/pdf")
    text = _pdf_text(data)
    assert "Request for quote" in text and f"WO-{wo.pk}" in text
    assert "Broken fence rail (persona)" in text
    assert world["sole_owner"].lot.street_address in text
    assert "$" not in text  # no amount before an approved quote
    assert world["sole_owner"].person.display_name not in text  # no owner name unless ticked
    (sent,) = _sends()
    assert (sent.work_order_id, sent.vendor_id, sent.sent_by_id) == (
        wo.pk,
        vendor.pk,
        world.user(who).pk,
    )
    assert (sent.mode, sent.estimate_id, sent.included_owner_contact) == ("rfq", None, False)
    assert sent.sent_by_role == ("manager" if who == "manager" else "board member")
    (event,) = effects.audit("work_order.sent_to_vendor")
    assert event.actor_id == world.user(who).pk
    assert event.metadata["mode"] == "rfq" and event.metadata["send_id"] == sent.pk
    assert "@" not in str(event.metadata) and "fence" not in str(event.metadata).lower()


@pytest.mark.scenario("ops.work_order_send")
@pytest.mark.parametrize("who", refused("ops.work_order_send"))
def test_everyone_else_is_refused_sending_or_previewing_a_work_order(
    world, as_, effects, work_order, who
):
    wo, _vendor = work_order
    effects.mark()
    client = as_(who)
    expect_refused(
        client.post(reverse("work_order_send", args=[wo.pk])), "ops.work_order_send", who
    )
    expect_refused(client.get(reverse("work_order_pdf", args=[wo.pk])), "ops.work_order_send", who)
    assert not effects.emails and _sends() == []
    assert not effects.audit("work_order.sent_to_vendor")


@pytest.mark.scenario("ops.work_order_send")
@pytest.mark.parametrize("who", ["auditor"])
def test_the_auditor_reads_the_work_order_without_a_send_button(world, as_, work_order, who):
    wo, _vendor = work_order
    page = as_(who).get(reverse("work_order_detail", args=[wo.pk]))
    assert page.status_code == 200
    assert reverse("work_order_send", args=[wo.pk]) not in page.content.decode()


@pytest.mark.scenario("ops.work_order_send")
@pytest.mark.parametrize("who", ["treasurer", "manager"])
def test_after_a_board_member_approves_the_quote_the_authorized_work_order_is_sent(
    world, as_, effects, work_order, who
):
    wo, _vendor = work_order
    estimate = _estimate(as_, wo)
    assert (estimate.amount_cents, estimate.note) == (125_000, "Q-2041")
    as_("secretary").post(
        reverse("work_order_action", args=[wo.pk, "approve_estimate"]),
        {"estimate": str(estimate.pk)},
    )
    (approval,) = _approvals()
    assert (approval.estimate_id, approval.approver_id, approval.amount_cents) == (
        estimate.pk,
        world.user("secretary").pk,
        125_000,
    )
    effects.mark()
    as_(who).post(reverse("work_order_send", args=[wo.pk]))
    (message,) = effects.emailed(VENDOR_EMAIL)
    assert f"WO-{wo.pk}" in message.subject and "authorized" in message.subject.lower()
    names = [a[0] for a in message.attachments]
    assert names[0] == f"work-order-WO-{wo.pk}.pdf"
    assert any("fence-quote" in n for n in names[1:]), names
    text = _pdf_text(message.attachments[0][1])
    assert "$1,250.00" in text and "not to exceed" in text and "Q-2041" in text
    (sent,) = _sends()
    assert (sent.mode, sent.estimate_id) == ("authorized", estimate.pk)
    (event,) = effects.audit("work_order.sent_to_vendor")
    assert event.metadata["estimate_id"] == estimate.pk and event.metadata["quote_attached"]


@pytest.mark.scenario("ops.work_order_send")
@pytest.mark.parametrize("who", ["manager"])
def test_the_manager_is_refused_approving_the_quote_they_entered(
    world, as_, effects, work_order, who
):
    from operations import work_order_send as wos

    wo, _vendor = work_order
    estimate = _estimate(as_, wo, by=who, amount="500.00")
    effects.mark()
    response = as_(who).post(
        reverse("work_order_action", args=[wo.pk, "approve_estimate"]),
        {"estimate": str(estimate.pk)},
    )
    assert response.status_code == 403
    assert _approvals() == [] and wos.send_plan(wo).mode == wos.RFQ
    assert not effects.audit("work_order.estimate_approved")


@pytest.mark.scenario("ops.work_order_send")
@pytest.mark.parametrize("who", ["president", "treasurer", "director"])
def test_a_board_member_is_refused_sending_their_own_homes_work_order(world, as_, effects, who):
    # The director joined a long-time owner's deed as joint owner today: their matter too.
    lot = world.lots["demo_join"] if who == "director" else world[who].lot
    wo, _vendor = _work_order(world, lot=lot, requester=who)
    effects.mark()
    response = as_(who).post(reverse("work_order_send", args=[wo.pk]))
    assert response.status_code == 302  # back to the page with the reason
    assert not effects.emails and _sends() == []
    (refusal,) = effects.audit("policy.own_matter_refused")
    assert refusal.actor_id == world.user(who).pk
    # Another board member sends it.
    other = _other_board_member(who)
    as_(other).post(reverse("work_order_send", args=[wo.pk]))
    (sent,) = _sends()
    assert sent.sent_by_id == world.user(other).pk


@pytest.mark.scenario("ops.work_order_send")
@pytest.mark.parametrize("who", ["manager", "director"])
def test_a_typed_address_is_saved_on_the_vendor_only_when_ticked(world, as_, effects, who):
    from operations.models import Vendor

    wo, vendor = _work_order(world, vendor_email="")
    page = as_(who).get(reverse("work_order_detail", args=[wo.pk])).content.decode()
    assert f"No email on record for {vendor.name}" in page
    effects.mark()
    as_(who).post(
        reverse("work_order_send", args=[wo.pk]),
        {"to_address": "roof@roofing.example", "save_email": "1"},
    )
    (message,) = effects.emails
    assert message.to == ["roof@roofing.example"]
    with _sys():
        assert Vendor.objects.get(pk=vendor.pk).email == "roof@roofing.example"
    (sent,) = _sends()
    assert sent.typed_address and sent.saved_to_vendor and sent.address_hash
    (saved,) = effects.audit("vendor.saved")
    assert saved.actor_id == world.user(who).pk


@pytest.mark.scenario("ops.work_order_send")
@pytest.mark.parametrize("who", ["secretary"])
def test_an_email_on_record_is_never_replaced_from_the_send_form(
    world, as_, effects, work_order, who
):
    from operations.models import Vendor

    wo, vendor = work_order
    effects.mark()
    as_(who).post(
        reverse("work_order_send", args=[wo.pk]),
        {"to_address": "other@fence.example", "save_email": "1"},
    )
    assert not effects.emails and _sends() == []
    with _sys():
        assert Vendor.objects.get(pk=vendor.pk).email == VENDOR_EMAIL


@pytest.mark.scenario("ops.work_order_send")
@pytest.mark.parametrize("who", ["president"])
def test_a_work_order_send_record_cannot_be_changed_or_deleted(world, as_, work_order, who):
    from django.db import connection, transaction

    from core.append_only import AppendOnlyError

    wo, _vendor = work_order
    as_(who).post(reverse("work_order_send", args=[wo.pk]))
    (sent,) = _sends()
    with pytest.raises(AppendOnlyError):
        sent.delete()
    with (
        pytest.raises(Exception),  # noqa: B017 - the DB trigger
        transaction.atomic(),  # a savepoint, so the refused update leaves the test usable
        connection.cursor() as cur,
    ):
        cur.execute("UPDATE operations_workordersend SET message_id = 'x'")
    (still,) = _sends()
    assert (still.pk, still.message_id) == (sent.pk, sent.message_id)  # unchanged


# --- Vendor tax forms: W-9 (vendor_tax_forms.yaml) -----------------------------------------


@pytest.fixture
def vendor_keys(settings):
    """The vendor document key W-9 files are encrypted with (a test-only value)."""
    from operations.tests.vendor_helpers import enable

    enable(settings)


@pytest.fixture
def older_vendor(world, vendor_keys):
    """Set-up: a vendor from before onboarding, with no W-9 on file."""
    from operations.models import Vendor

    with _sys():
        return Vendor.objects.create(
            name="Hedge Helpers (fictional)",
            email="hedge@vendor.example",
            active=True,
            w9_on_file=False,
        )


def _w9_form(**extra):
    from operations.tests.vendor_helpers import pdf

    data = {
        "legal_name": "Hedge Helpers LLC (fictional)",
        "dba": "",
        "entity_type": "smllc",
        "tin_type": "ssn",
        "tin_last4": "0002",
        "w9_revision_confirmed": "on",
        "file": pdf("paper-w9.pdf"),
    }
    data.update(extra)
    return data


def _seen(rnd) -> dict:
    """What the round's page sends along: the version that was read."""
    from operations import vendor_onboarding as vo

    with _sys():
        return {"seen": vo.approved_version(rnd)}


def _approve_on_the_page(as_, rnd, *, skip: str) -> list[str]:
    """Board members approve on the round's page until the security level's
    count is reached (D111), never the person who recorded it."""
    from operations.models import RoundStatus

    approvers = []
    for key in BOARD:
        rnd.refresh_from_db()
        if rnd.status != RoundStatus.SUBMITTED:
            break
        if key == skip:
            continue
        response = as_(key).post(
            reverse("vendor_onboarding_action", args=[rnd.pk, "approve"]), _seen(rnd)
        )
        assert response.status_code == 302
        approvers.append(key)
    rnd.refresh_from_db()
    assert rnd.status == RoundStatus.APPROVED
    return approvers


@pytest.mark.scenario("vendors.w9_record")
@pytest.mark.parametrize("who", allowed("vendors.w9_record"))
def test_board_member_or_manager_records_a_w9_that_other_board_members_approve(
    world, as_, effects, older_vendor, who, monkeypatch
):
    before_0870(monkeypatch, "vendor.activate")
    from operations import vendor_onboarding as vo
    from operations.models import OnboardingRound, RoundMode, RoundStatus, VendorProfile

    vendor = older_vendor
    effects.mark()
    response = as_(who).post(reverse("vendor_onboarding_w9", args=[vendor.pk]), _w9_form())
    assert response.status_code == 302
    with _sys():
        rnd = OnboardingRound.objects.get(vendor=vendor)
    assert (rnd.mode, rnd.items, rnd.status) == (RoundMode.UPDATE, ["w9"], RoundStatus.SUBMITTED)
    (event,) = effects.audit("vendor.w9_recorded")
    assert event.actor_id == world.user(who).pk and "0002" not in str(event.metadata)
    assert not vo.w9_on_file(vendor)  # not until the board approves
    if who in BOARD:  # whoever recorded it is refused approving it
        as_(who).post(reverse("vendor_onboarding_action", args=[rnd.pk, "approve"]), _seen(rnd))
        rnd.refresh_from_db()
        assert rnd.status == RoundStatus.SUBMITTED
    approvers = _approve_on_the_page(as_, rnd, skip=who)
    assert approvers and who not in approvers
    assert vo.w9_on_file(vendor)
    with _sys():
        profile = VendorProfile.objects.get(vendor=vendor)
    # Only the kind and the last four digits are kept, never a whole number.
    assert (profile.legal_name, profile.entity_type) == ("Hedge Helpers LLC (fictional)", "smllc")
    assert (profile.tin_type, profile.tin_last4) == ("ssn", "0002")


@pytest.mark.scenario("vendors.w9_record")
@pytest.mark.parametrize("who", refused("vendors.w9_record"))
def test_everyone_else_is_refused_recording_a_w9(world, as_, effects, older_vendor, who):
    from operations.models import OnboardingRound, VendorFile

    client = as_(who)
    effects.mark()
    expect_refused(
        client.post(reverse("vendor_onboarding_w9", args=[older_vendor.pk]), _w9_form()),
        "vendors.w9_record",
        who,
    )
    expect_refused(
        client.get(reverse("vendor_onboarding_vendor", args=[older_vendor.pk])),
        "vendors.w9_record",
        who,
    )
    with _sys():
        assert not OnboardingRound.objects.filter(vendor=older_vendor).exists()
        assert not VendorFile.objects.exists()
    assert not effects.audit("vendor.w9_recorded")


def _invoice(world, vendor, state="approved", cents=50_000):
    """Set-up: an invoice entered by the manager."""
    from operations.models import ExpenseCategory, Invoice

    with _sys():
        cat, _ = ExpenseCategory.objects.get_or_create(code="5100", defaults={"name": "Grounds"})
        return Invoice.objects.create(
            vendor=vendor,
            number=f"PERSONA-{Invoice.objects.count() + 1}",
            invoice_date=timezone.localdate(),
            amount_cents=cents,
            category=cat,
            entered_by=world.user("manager"),
            state=state,
        )


@pytest.mark.scenario("vendors.w9_record")
@pytest.mark.parametrize("who", ["manager", "treasurer"])
def test_a_missing_w9_is_requested_and_the_vendor_opens_only_the_form_its_link_gives(
    world, as_, effects, client_factory, older_vendor, who
):
    from core.my_items import items_for
    from operations.models import OnboardingRound
    from operations.tests.vendor_helpers import send_open_link

    inv = _invoice(world, older_vendor)
    title = f"Request W-9 from {older_vendor.name}"
    page = as_(who).get(reverse("invoice_detail", args=[inv.pk])).content.decode()
    assert "invoice-w9-warning" in page
    for key in SIGNED_IN:
        mine = [i.title for i in items_for(world.user(key))]
        assert (title in mine) is (key in (*BOARD, "manager")), key
    effects.mark()
    response = as_(who).post(
        reverse("vendor_onboarding_vendor_action", args=[older_vendor.pk, "request_w9"])
    )
    assert response.status_code == 302
    with _sys():
        rnd = OnboardingRound.objects.get(vendor=older_vendor)
    assert rnd.items == ["w9"]
    token = send_open_link(rnd)  # the worker's email step
    (message,) = effects.emailed("hedge@vendor.example")
    assert f"/vendor-form/start/{token}/" in message.body
    # The vendor: no login; the link opens the W-9 form and nothing else.
    vendor_client = client_factory()
    assert vendor_client.get(reverse("vendor_onboarding_start", args=[token])).status_code == 302
    form = vendor_client.get(reverse("vendor_onboarding_form")).content.decode()
    assert 'name="tin_last4"' in form and 'name="legal_name"' in form
    away = vendor_client.get(reverse("vendor_onboarding_vendor", args=[older_vendor.pk]))
    assert away.status_code == 302 and away["Location"].startswith(reverse("account_login"))
    assert title not in [i.title for i in items_for(world.user(who))]


def _onboarded_vendor(world, as_):
    """Set-up: the manager invites a vendor, the vendor fills in the public form with
    their W-9 (the helpers act as the vendor), the board approves it on the page."""
    from operations import vendor_onboarding as vo
    from operations.tests.vendor_helpers import fill_and_submit

    vendor = vo.invite_vendor(
        name="Pond Pros (fictional)",
        email="pond@vendor.example",
        services="Pond care",
        vendor_type="contractor",
        actor=world.user("manager"),
    )
    with _sys():
        rnd = vendor.onboarding_rounds.get()
    fill_and_submit(rnd)
    _approve_on_the_page(as_, rnd, skip="")
    return vendor, rnd


def _w9_file(rnd):
    from operations.models import VendorFile

    with _sys():
        return VendorFile.objects.get(round=rnd, kind="w9")


@pytest.mark.scenario("vendors.w9_view")
@pytest.mark.parametrize("who", allowed("vendors.w9_view"))
def test_a_board_member_sees_the_masked_number_and_opens_the_w9_audited(
    world, as_, effects, vendor_keys, who
):
    from operations.tests.vendor_helpers import FAKE_W9

    vendor, rnd = _onboarded_vendor(world, as_)
    w9 = _w9_file(rnd)
    page = as_(who).get(reverse("vendor_onboarding_vendor", args=[vendor.pk])).content.decode()
    assert "EIN ••-•••0001" in page
    effects.mark()
    opened = as_(who).get(reverse("vendor_onboarding_file", args=[rnd.pk, w9.pk]))
    assert opened.status_code == 200 and opened.content == FAKE_W9
    (event,) = effects.audit("vendor.w9_viewed")
    assert event.actor_id == world.user(who).pk and "0001" not in str(event.metadata)


@pytest.mark.scenario("vendors.w9_view")
@pytest.mark.parametrize("who", refused("vendors.w9_view"))
def test_everyone_else_is_refused_the_w9_and_its_number(world, as_, effects, vendor_keys, who):
    vendor, rnd = _onboarded_vendor(world, as_)
    w9 = _w9_file(rnd)
    effects.mark()
    client = as_(who)
    expect_refused(
        client.get(reverse("vendor_onboarding_file", args=[rnd.pk, w9.pk])), "vendors.w9_view", who
    )
    page = client.get(reverse("vendor_onboarding_vendor", args=[vendor.pk]))
    if who == "manager":
        # The manager works the vendor's page, without the number.
        assert page.status_code == 200 and "•••0001" not in page.content.decode()
    else:
        expect_refused(page, "vendors.w9_view", who)
    assert not effects.audit("vendor.w9_viewed")


# --- The 1099 list (vendor_tax_forms.yaml) ---------------------------------------------------


def _paid_vendor(world, cents, name="Mowing Crew (fictional)"):
    """Set-up: a vendor with a W-9 on file, paid by check last calendar year."""
    from operations.models import InvoicePayment, Vendor, VendorProfile

    year = timezone.localdate().year - 1
    with _sys():
        vendor = Vendor.objects.create(
            name=name, active=True, address="1 Demo Lane\nNowhere, PA 19000", w9_on_file=True
        )
        VendorProfile.objects.create(
            vendor=vendor,
            status="active",
            vendor_type="landscaping",
            entity_type="smllc",
            legal_name=f"{name} LLC",
            approved_at=timezone.now(),
            w9_received_on=datetime.date(year, 2, 1),
            tin_type="ein",
            tin_last4="0003",
        )
    inv = _invoice(world, vendor, state="paid", cents=cents)
    with _sys():
        InvoicePayment.objects.create(
            invoice=inv,
            paid_on=datetime.date(year, 6, 1),
            method="check",
            amount_cents=cents,
            recorded_by=world.user("treasurer"),
        )
    return vendor, year


def _filing_rows(client, year) -> list[dict]:
    response = client.get(reverse("tax_download") + f"?year={year}&format=1099_csv")
    assert response.status_code == 200 and response["Content-Type"].startswith("text/csv")
    body = b"".join(response.streaming_content) if response.streaming else response.content
    rows = list(_csv.reader(io.StringIO(body.decode())))
    return [dict(zip(rows[0], row, strict=True)) for row in rows[1:]]


@pytest.mark.scenario("vendors.1099_list")
@pytest.mark.parametrize("who", allowed("vendors.1099_list"))
def test_board_member_or_auditor_reads_the_1099_list_and_filing_csv(world, as_, effects, who):
    _paid_vendor(world, 200_000)  # exactly the default $2,000.00 threshold: listed
    _paid_vendor(world, 199_999, name="Just Below (fictional)")  # one cent under: not listed
    year = timezone.localdate().year - 1
    page = as_(who).get(reverse("tax_worksheet") + f"?year={year}")
    assert page.status_code == 200 and "checklist-1099" in page.content.decode()
    effects.mark()
    rows = _filing_rows(as_(who), year)
    assert [r["Recipient Name"] for r in rows] == ["Mowing Crew (fictional) LLC"]
    (row,) = rows
    assert row["1099-NEC Box 1 Nonemployee Compensation"] == "2000.00"
    assert (row["Address"], row["City"], row["State"], row["ZIP"]) == (
        "1 Demo Lane",
        "Nowhere",
        "PA",
        "19000",
    )
    # The board matches the last four digits to the W-9; the auditor gets not even those.
    assert row["TIN Last 4 (match to the W-9)"] == ("" if who == "auditor" else "0003")
    (event,) = effects.audit("tax.exported")
    assert event.actor_id == world.user(who).pk
    assert event.metadata["format"] == "1099_csv" and event.metadata["count"] == 1
    assert "Mowing" not in str(event.metadata)


@pytest.mark.scenario("vendors.1099_list")
@pytest.mark.parametrize("who", refused("vendors.1099_list"))
def test_everyone_else_is_refused_the_1099_list(world, as_, effects, who):
    _paid_vendor(world, 250_000)
    year = timezone.localdate().year - 1
    client = as_(who)
    effects.mark()
    expect_refused(client.get(reverse("tax_worksheet") + f"?year={year}"), "vendors.1099_list", who)
    expect_refused(
        client.get(reverse("tax_download") + f"?year={year}&format=1099_csv"),
        "vendors.1099_list",
        who,
    )
    assert not effects.audit("tax.exported")


# --- Community vendor reviews (vendor_reviews.yaml) ----------------------------------------


@pytest.fixture
def reviews_on(world, switch_feature):
    """The board switches vendor reviews on (off by default)."""
    from community import vendor_reviews as svc

    svc.ensure_default_trades()  # a migrated test database may lack the seeded rows
    switch_feature("vendor_reviews", True)


def _plumbing():
    from community.models import VendorTrade

    with _sys():
        return VendorTrade.objects.get(name="Plumbing")


def _write_review_on_the_page(world, as_, who, *, name="Persona Plumbing (fictional)"):
    """``who`` writes a review of a new business on the write page; returns it."""
    from community.models import VendorReview

    today = timezone.localdate()
    data = {
        "new": "1",
        "name": name,
        "trade": str(_plumbing().pk),
        "confirm_new": "True",
        "rating": "5",
        "work_kind": "Replaced a water heater",
        "work_month": str(today.month),
        "work_year": str(today.year),
        "cost_band": "500_2000",
        "text": "They came on time, explained everything and cleaned up afterwards.",
        "hire_again": "yes",
    }
    if len(world[who].lots) > 1:
        data["lot"] = str(world[who].lots[0].pk)
    response = as_(who).post(reverse("vendor_review_write"), data)
    assert response.status_code == 302, response.content.decode()[:500]
    assert response["Location"] == reverse("vendor_review_mine")
    with _sys():
        return VendorReview.objects.filter(author=world.user(who)).latest("id")


def _decide_review(client, review, action, **data):
    """Approve or decline as the board's page sends it: with the version it showed."""
    return client.post(
        reverse("vendor_review_decide", args=[review.pk, action]),
        {"version": review.latest_revision_id, **data},
    )


def _reviews():
    from community.models import VendorReview

    with _sys():
        return list(VendorReview.objects.order_by("id"))


@pytest.mark.scenario("vendors.reviews_write")
@pytest.mark.parametrize("who", allowed("vendors.reviews_write"))
def test_resident_writes_a_review_that_waits_for_the_board_and_then_shows(
    world, as_, effects, reviews_on, who
):
    effects.mark()
    review = _write_review_on_the_page(world, as_, who)
    assert review.state == "pending" and review.lot_id == world[who].lots[0].pk
    (written,) = effects.audit("vendor_review.submitted")
    assert written.actor_id == world.user(who).pk and "water" not in str(written.metadata)
    # Nothing shows before the board decides; the writer sees it waiting.
    reader = "view_only" if who != "view_only" else "joint_b"
    assert "Persona Plumbing" not in as_(reader).get(reverse("vendor_reviews")).content.decode()
    assert "waiting" in as_(who).get(reverse("vendor_review_mine")).content.decode().lower()
    effects.mark()
    _decide_review(as_(_other_board_member(who)), review, "approve")
    review.refresh_from_db()
    assert review.state == "approved"
    (told,) = effects.emailed(who)
    assert "approved" in told.subject.lower()
    page = as_(reader).get(reverse("vendor_review_vendor", args=[review.vendor_id]))
    assert page.status_code == 200 and "Replaced a water heater" in page.content.decode()


@pytest.mark.scenario("vendors.reviews_write")
@pytest.mark.parametrize("who", refused("vendors.reviews_write"))
def test_everyone_else_is_refused_writing_a_review(world, as_, effects, reviews_on, who):
    from community.models import CommunityVendor

    effects.mark()
    client = as_(who)
    expect_refused(client.get(reverse("vendor_review_write")), "vendors.reviews_write", who)
    expect_refused(
        client.post(
            reverse("vendor_review_write"),
            {"new": "1", "name": "Sneaky Co", "trade": str(_plumbing().pk), "rating": "1"},
        ),
        "vendors.reviews_write",
        who,
    )
    with _sys():
        assert not CommunityVendor.objects.exists()
    assert _reviews() == [] and not effects.audit("vendor_review.submitted")


@pytest.mark.scenario("vendors.reviews_read")
@pytest.mark.parametrize("who", allowed("vendors.reviews_read"))
def test_member_reads_an_approved_review_with_its_rating(world, as_, reviews_on, who):
    writer = "joint_a" if who != "joint_a" else "sole_owner"
    review = _write_review_on_the_page(world, as_, writer)
    _decide_review(as_(_other_board_member(who)), review, "approve")
    listing = as_(who).get(reverse("vendor_reviews"))
    assert listing.status_code == 200
    text = listing.content.decode()
    assert "Persona Plumbing (fictional)" in text and "5 of 5" in text
    page = as_(who).get(reverse("vendor_review_vendor", args=[review.vendor_id]))
    assert "Replaced a water heater" in page.content.decode()


@pytest.mark.scenario("vendors.reviews_read")
@pytest.mark.parametrize("who", refused("vendors.reviews_read"))
def test_the_former_owner_sysadmin_and_signed_out_are_refused_reviews(world, as_, reviews_on, who):
    review = _write_review_on_the_page(world, as_, "joint_a")
    _decide_review(as_("secretary"), review, "approve")
    client = as_(who)
    expect_refused(client.get(reverse("vendor_reviews")), "vendors.reviews_read", who)
    expect_refused(
        client.get(reverse("vendor_review_vendor", args=[review.vendor_id])),
        "vendors.reviews_read",
        who,
    )


@pytest.mark.scenario("vendors.reviews_decide")
@pytest.mark.parametrize("who", allowed("vendors.reviews_decide"))
def test_board_member_declines_a_review_with_a_reason_the_writer_is_told(
    world, as_, effects, reviews_on, who
):
    review = _write_review_on_the_page(world, as_, "sole_owner")
    # Without a reason nothing is decided.
    _decide_review(as_(who), review, "decline", reason="")
    review.refresh_from_db()
    assert review.state == "pending"
    effects.mark()
    _decide_review(as_(who), review, "decline", reason="Names a neighbor")
    review.refresh_from_db()
    assert review.state == "declined"
    (told,) = effects.emailed("sole_owner")
    assert "declined" in told.subject.lower()
    (decided,) = effects.audit("vendor_review.decided")
    assert decided.actor_id == world.user(who).pk and "neighbor" not in str(decided.metadata)
    mine = as_("sole_owner").get(reverse("vendor_review_mine")).content.decode()
    assert "Names a neighbor" in mine
    # A decision is final.
    _decide_review(as_(_other_board_member(who)), review, "approve")
    review.refresh_from_db()
    assert review.state == "declined"


@pytest.mark.scenario("vendors.reviews_decide")
@pytest.mark.parametrize("who", BOARD)
def test_board_member_is_refused_deciding_their_own_review(world, as_, effects, reviews_on, who):
    review = _write_review_on_the_page(world, as_, who)
    page = as_(who).get(reverse("vendor_review_moderation")).content.decode()
    assert reverse("vendor_review_decide", args=[review.pk, "approve"]) not in page
    effects.mark()
    _decide_review(as_(who), review, "approve")
    review.refresh_from_db()
    assert review.state == "pending" and not effects.emails
    (refusal,) = effects.audit("policy.own_matter_refused")
    assert refusal.actor_id == world.user(who).pk


@pytest.mark.scenario("vendors.reviews_decide")
@pytest.mark.parametrize("who", refused("vendors.reviews_decide"))
def test_everyone_else_is_refused_deciding_a_review(world, as_, effects, reviews_on, who):
    review = _write_review_on_the_page(world, as_, "sole_owner")
    client = as_(who)
    effects.mark()
    expect_refused(
        client.post(reverse("vendor_review_decide", args=[review.pk, "approve"])),
        "vendors.reviews_decide",
        who,
    )
    review.refresh_from_db()
    assert review.state == "pending" and not effects.emails
    assert not effects.audit("vendor_review.decided")
    queue = client.get(reverse("vendor_review_moderation"))
    if who == "manager":
        # The manager reads the queue and decides nothing.
        text = queue.content.decode()
        assert queue.status_code == 200 and "Persona Plumbing" in text
        assert reverse("vendor_review_decide", args=[review.pk, "approve"]) not in text
    else:
        expect_refused(queue, "vendors.reviews_decide", who)


@pytest.mark.scenario("vendors.reviews_write")
@pytest.mark.parametrize("who", ["joint_b", "tenant", "president", "two_lots"])
def test_a_resident_gets_404_withdrawing_someone_elses_review(world, as_, reviews_on, who):
    review = _write_review_on_the_page(world, as_, "joint_a")
    _decide_review(as_("secretary"), review, "approve")
    client = as_(who)
    assert client.get(reverse("vendor_review_edit", args=[review.pk])).status_code == 404
    withdraw = client.post(reverse("vendor_review_action", args=[review.pk, "withdraw"]))
    assert withdraw.status_code == 404
    review.refresh_from_db()
    assert review.state == "approved"
    # The writer withdraws it.
    as_("joint_a").post(reverse("vendor_review_action", args=[review.pk, "withdraw"]))
    review.refresh_from_db()
    assert review.state == "withdrawn"


# --- Background runs (background_work.yaml) ------------------------------------------------


def _press_package(as_, who, press="persona-1"):
    year = timezone.localdate().year  # the current fiscal year has started
    return as_(who).post(reverse("year_end_package"), {"year": str(year), "run_key": press})


def _runs():
    from core.models import BackgroundRun

    with _sys():
        return list(BackgroundRun.objects.filter(kind="ledger.year_end_package"))


@pytest.mark.scenario("ops.background_runs")
@pytest.mark.parametrize("who", allowed("ops.background_runs"))
def test_board_member_or_auditor_press_is_one_run_on_the_worker_with_a_panel(
    world, as_, effects, who
):
    from core import background

    with mock.patch("core.background._defer") as defer:
        for _ in range(2):  # a double press or a reload finds the same run
            assert _press_package(as_, who).status_code == 302
        effects.flush()
    (run,) = _runs()
    assert (run.requested_by_id, run.state) == (world.user(who).pk, "queued")
    defer.assert_called_once_with(run.pk)  # queued for the worker, never built in the page
    url = reverse("background_status", args=[run.pk])
    for key in allowed("ops.background_runs"):
        page = as_(key).get(url)
        assert page.status_code == 200 and page["Cache-Control"] == "no-store", key
    state = background.execute(run.pk)  # the worker's job, as the person who pressed
    run.refresh_from_db()
    assert state == run.state
    if state == "done":
        assert run.message.startswith("Package built:") and run.result_url
    else:
        assert state == "failed" and run.error and "Traceback" not in run.error
    assert "data-poll" not in as_(who).get(url).content.decode()  # a finished panel stops


@pytest.mark.scenario("ops.background_runs")
@pytest.mark.parametrize("who", refused("ops.background_runs"))
def test_everyone_else_is_refused_the_press_and_the_panel(world, as_, who):
    with mock.patch("core.background._defer"):
        _press_package(as_, "treasurer")
        response = _press_package(as_, who, press="other")
    (run,) = _runs()  # only the treasurer's
    expect_refused(response, "ops.background_runs", who)
    panel = as_(who).get(reverse("background_status", args=[run.pk]))
    if who in NO_SESSION:
        expect_refused(panel, "ops.background_runs", who)
    else:
        assert panel.status_code == 404, who  # someone else's run is out of scope


# --- Server tasks (ops_043.yaml, ops_045.yaml) and provider tests (ops_050.yaml) -----------

BACKUP = "local:2026-11-20T0230Z"  # a name the agent listed, not a date the test depends on


def _agent_answers():
    """Set-up: the server's agent reported in a moment ago, with one listed backup."""
    from core.models import UpdateStatus

    now = timezone.now()
    with _sys():
        UpdateStatus.objects.update_or_create(
            pk=1,
            defaults={
                "agent_seen_at": now,
                "backup_points": {
                    "at": now.isoformat(),
                    "local": [
                        {
                            "stamp": BACKUP.split(":", 1)[1],
                            "size_kb": 5300,
                            "version": "0.44.0-abc1234",
                            "kept": False,
                        }
                    ],
                    "offsite": [],
                    "offsite_at": now.isoformat(),
                },
            },
        )


def _tasks():
    from core.models import HostTask

    with _sys():
        return list(HostTask.objects.order_by("id"))


def _job_changes():
    return (
        (reverse("job_time", args=["late_fees"]), {"run_at": "11:40"}),
        (reverse("restart_window"), {"start": "01:15", "end": "02:00", "software_day": "0"}),
    )


@pytest.mark.scenario("ops.scheduled_jobs")
@pytest.mark.parametrize(
    "who", [*allowed("ops.scheduled_jobs"), "manager", "auditor", "sole_owner"]
)
def test_autoschedule_moves_jobs_for_the_sysadmin_only(world, as_, effects, who):
    from core import job_plan
    from core.models import JobTime

    client, plan = as_(who), job_plan.propose()
    effects.mark()
    codes = (
        client.get(reverse("autoschedule")).status_code,
        client.post(reverse("autoschedule"), {"plan": plan.token}).status_code,
    )
    moved = effects.audit("system.job_time_saved")
    if who == "sysadmin":
        assert codes == (200, 302) and len(moved) == len(plan.moves) == JobTime.objects.count()
    else:
        assert codes == (403, 403) and moved == [] and not JobTime.objects.exists()


@pytest.mark.scenario("ops.scheduled_jobs")
@pytest.mark.parametrize("who", allowed("ops.scheduled_jobs"))
def test_the_sysadmin_moves_a_job_and_the_window_and_the_board_reads(world, as_, effects, who):
    from core.models import JobTime, RestartWindow

    client = as_(who)
    effects.mark()
    page = client.get(reverse("scheduled_jobs")).content.decode()
    assert "Late fees" in page and "Restart window" in page
    codes = [client.post(url, data).status_code for url, data in _job_changes()]
    if who != "sysadmin":
        assert codes == [403, 403] and not JobTime.objects.exists()
        assert effects.audit("system.job_time_saved") == []
        return
    assert codes == [302, 302]
    [moved] = effects.audit("system.job_time_saved")
    assert (moved.metadata["job"], moved.metadata["to"]) == ("late_fees", "11:40")
    assert len(effects.audit("system.restart_window_saved")) == 1
    assert RestartWindow.objects.get().software_day == 0


@pytest.mark.scenario("ops.scheduled_jobs")
@pytest.mark.parametrize("who", refused("ops.scheduled_jobs"))
def test_nobody_else_sees_or_moves_scheduled_jobs(world, as_, effects, who):
    client = as_(who)
    effects.mark()
    expect_refused(client.get(reverse("scheduled_jobs")), "ops.scheduled_jobs", who)
    for url, data in _job_changes():
        expect_refused(client.post(url, data), "ops.scheduled_jobs", who)
    assert effects.audit("system.job_time_saved") == []


@pytest.mark.scenario("ops.server_tasks")
@pytest.mark.parametrize("who", allowed("ops.server_tasks"))
def test_sysadmin_restarts_the_portal_once_confirmed_and_at_most_every_ten_minutes(
    world, as_, effects, who
):
    from core import host_tasks
    from core.models import HostTask

    _agent_answers()
    url = reverse("system_restart")
    assert as_(who).get(url).status_code == 200
    as_(who).post(url, {"confirm": "yes"})  # anything but the page's value: nothing
    assert _tasks() == []
    effects.mark()
    response = as_(who).post(url, {"confirm": host_tasks.RESTART_CONFIRM_VALUE})
    assert response.status_code == 302
    (task,) = _tasks()
    assert (task.kind, task.state, task.requested_by_id) == (
        "restart_app",
        "requested",
        world.user(who).pk,
    )
    (event,) = effects.audit("system.task_requested")
    assert event.actor_id == world.user(who).pk and event.metadata == {"kind": "restart_app"}
    with _sys():
        HostTask.objects.filter(pk=task.pk).update(state="succeeded", finished_at=timezone.now())
    as_(who).post(url, {"confirm": host_tasks.RESTART_CONFIRM_VALUE})
    assert len(_tasks()) == 1  # the cool-down


@pytest.mark.scenario("ops.server_tasks")
@pytest.mark.parametrize("who", allowed("ops.server_tasks"))
def test_sysadmin_restores_a_listed_backup_and_the_board_is_told(world, as_, effects, who):
    _agent_answers()
    url = reverse("backup_restore")
    # Just signed in with the authenticator app: a fresh second factor.
    assert as_(who).get(url).status_code == 200
    for bad in (
        {"backup": "local:../../etc", "confirm": "RESTORE"},
        {"backup": "local:2026-11-21T0230Z", "confirm": "RESTORE"},  # not listed
        {"backup": BACKUP, "confirm": "restore"},
    ):
        as_(who).post(url, bad)
    assert _tasks() == []
    effects.mark()
    response = as_(who).post(url, {"backup": BACKUP, "confirm": "RESTORE"})
    assert response.status_code == 302
    (task,) = _tasks()
    assert (task.kind, task.backup, task.requested_by_id) == (
        "restore_backup",
        BACKUP,
        world.user(who).pk,
    )
    (event,) = effects.audit("system.task_requested")
    assert event.metadata == {"kind": "restore_backup", "backup": BACKUP}
    assert _told(effects) == {*BOARD, "sysadmin"}
    for key in (*BOARD, "sysadmin"):
        assert all("restore" in m.subject.lower() for m in effects.emailed(key))
    history = ops_page(as_("treasurer"), "server_tasks").content.decode()
    assert "Restore from a backup" in history  # the board sees it in the history


@pytest.mark.scenario("ops.server_tasks")
@pytest.mark.parametrize("who", refused("ops.server_tasks"))
def test_everyone_else_is_refused_restarting_or_restoring(world, as_, effects, who):
    from core import host_tasks

    _agent_answers()
    client = as_(who)
    effects.mark()
    for name in ("system_restart", "backup_restore"):
        expect_refused(client.get(reverse(name)), "ops.server_tasks", who)
    expect_refused(
        client.post(reverse("system_restart"), {"confirm": host_tasks.RESTART_CONFIRM_VALUE}),
        "ops.server_tasks",
        who,
    )
    expect_refused(
        client.post(reverse("backup_restore"), {"backup": BACKUP, "confirm": "RESTORE"}),
        "ops.server_tasks",
        who,
    )
    assert _tasks() == [] and not effects.emails
    assert not effects.audit("system.task_requested")


@pytest.mark.scenario("ops.server_tasks")
@pytest.mark.parametrize("who", allowed("ops.server_tasks"))
def test_a_finished_restore_emails_its_result_once_without_log_lines(world, effects, who):
    from core.models import HostTask

    start = timezone.now() - datetime.timedelta(seconds=95)
    with _sys():  # set-up: the agent wrote the finished task back
        HostTask.objects.create(
            kind="restore_backup",
            requested_by=world.user(who),
            state="succeeded",
            started_at=start,
            finished_at=start + datetime.timedelta(seconds=95),
            summary="Restored the backup",
            output_tail="owner someone@example.com\nHOA_OWNER_DB_PASSWORD=[hidden]",
        )
    effects.mark()
    call_command("record_host_tasks")  # the worker's command
    assert _told(effects) == {*BOARD, "sysadmin"}  # a restore also tells the board
    (mine,) = effects.emailed(who)
    assert "succeeded" in mine.subject and "1 min 35 s" in mine.body
    assert "/ops/tasks/" in mine.body
    assert "someone@example.com" not in mine.body and "PASSWORD" not in mine.body
    effects.mark()
    call_command("record_host_tasks")
    assert not effects.emails  # once


def _sheets():
    from core.models import EmergencySheet, EmergencySheetEvent

    return list(EmergencySheet.objects.order_by("pk")), list(
        EmergencySheetEvent.objects.order_by("pk").values_list("kind", "by_id")
    )


@pytest.mark.scenario("ops.emergency_sheet")
@pytest.mark.parametrize("who", allowed("ops.emergency_sheet"))
def test_a_sysadmin_prints_the_emergency_sheet_and_the_board_or_sysadmin_confirms_it(
    world, as_, effects, who
):
    effects.mark()
    refused_print = as_(who).post(reverse("emergency_sheet_print"))
    if who == "sysadmin":
        assert refused_print.status_code == 200
        assert refused_print.content.startswith(b"%PDF-")
    else:  # the board confirms the envelope; it never prints
        assert refused_print.status_code == 403
        assert _sheets() == ([], [])
        assert effects.audit("system.emergency_sheet_printed") == []
        as_("sysadmin").post(reverse("emergency_sheet_print"))
    ([sheet], events) = _sheets()
    assert events == [] and sheet.printed_by_id == world.user("sysadmin").pk
    [printed] = effects.audit("system.emergency_sheet_printed")
    assert printed.metadata == {"sheet": sheet.pk}
    page = as_(who).get(reverse("emergency_sheet")).content.decode()
    assert f"o. {sheet.number}" in page
    as_(who).post(reverse("emergency_sheet"), {"sheet": sheet.number, "kind": "stored"})
    assert _sheets()[1] == [("stored", world.user(who).pk)]


@pytest.mark.scenario("ops.emergency_sheet")
def test_a_sysadmin_types_where_things_are_kept_and_the_board_never_sees_it(world, as_, effects):
    from core.models import EmergencySheetAnswer

    effects.mark()
    url, form = reverse("emergency_sheet_lines"), {"seen": "", "line-server": "Safe in the study"}
    for who in BOARD:
        assert as_(who).get(url).status_code == 403
        assert as_(who).post(url, form).status_code == 403
    assert not EmergencySheetAnswer.objects.exists()
    assert as_("sysadmin").post(url, form).status_code == 302
    assert EmergencySheetAnswer.objects.get().slot == "server"
    [event] = effects.audit("system.emergency_sheet_lines_changed")
    assert event.metadata == {"lines": 1}
    assert "Safe in the study" not in as_(BOARD[0]).get(reverse("emergency_sheet")).content.decode()


@pytest.mark.scenario("ops.emergency_sheet")
@pytest.mark.parametrize("who", refused("ops.emergency_sheet"))
def test_nobody_else_sees_prints_or_confirms_the_emergency_sheet(world, as_, effects, who):
    as_("sysadmin").post(reverse("emergency_sheet_print"))
    ([sheet], _) = _sheets()
    client = as_(who)
    effects.mark()
    url = reverse("emergency_sheet")
    expect_refused(client.get(url), "ops.emergency_sheet", who)
    expect_refused(client.post(reverse("emergency_sheet_print")), "ops.emergency_sheet", who)
    expect_refused(
        client.post(url, {"sheet": sheet.number, "kind": "stored"}), "ops.emergency_sheet", who
    )
    assert _sheets() == ([sheet], [])
    assert effects.audit("system.emergency_sheet_printed") == []


def _failed_backup():
    from core.models import FailedWork

    now = timezone.now()
    return FailedWork.objects.create(
        source="server", key="backup", name="backup", state="open", first_at=now, last_at=now
    )


@pytest.mark.scenario("ops.failed_work")
@pytest.mark.parametrize("who", allowed("ops.failed_work"))
def test_the_board_and_sysadmin_deal_with_failed_work(world, as_, effects, who):
    row, url = _failed_backup(), reverse("failed_work")
    effects.mark()
    page = as_(who).get(url).content.decode()
    assert "not in a backup yet" in page and "Run it again" in page
    as_(who).post(url, {"row": row.pk, "do": "close"})
    row.refresh_from_db()
    assert (row.state, row.ended_by_id) == ("closed", world.user(who).pk)
    [event] = effects.audit("system.failed_work_closed")
    assert event.metadata == {"source": "server", "work": "backup"}


@pytest.mark.scenario("ops.failed_work")
@pytest.mark.parametrize("who", refused("ops.failed_work"))
def test_nobody_else_sees_or_runs_failed_work(world, as_, effects, who):
    row, url = _failed_backup(), reverse("failed_work")
    client = as_(who)
    effects.mark()
    expect_refused(client.get(url), "ops.failed_work", who)
    expect_refused(client.post(url, {"row": row.pk, "do": "close"}), "ops.failed_work", who)
    row.refresh_from_db()
    assert row.state == "open" and effects.audit("system.failed_work_closed") == []


@pytest.mark.scenario("ops.server_tasks")
@pytest.mark.parametrize("who", allowed("ops.server_tasks"))
def test_sysadmin_frees_disk_space_and_reads_how_much_went(world, as_, effects, who):
    """0.88.0: Free disk space removes what earlier updates left on the server;
    the result says how much was freed, in plain words, no path or command."""
    from core.models import HostTask

    _agent_answers()
    page = ops_page(as_(who), "server_tasks").content.decode()
    assert "Free disk space" in page and "free-disk" not in page
    effects.mark()
    response = as_(who).post(reverse("server_tasks"), {"kind": "free_disk"})
    assert response.status_code == 302
    (task,) = _tasks()
    assert (task.kind, task.state, task.requested_by_id) == (
        "free_disk",
        "requested",
        world.user(who).pk,
    )
    (event,) = effects.audit("system.task_requested")
    assert event.metadata == {"kind": "free_disk"}
    summary = "Freed 1.2GiB (1288490188 bytes): 3 old portal image(s) removed, 2 kept, build cache at most 2GB."
    with _sys():  # the agent wrote the result back
        HostTask.objects.filter(pk=task.pk).update(
            state="succeeded", finished_at=timezone.now(), summary=summary
        )
    page = ops_page(as_(who), "server_tasks").content.decode()
    assert "Freed 1.2GiB" in page and "/var/lib" not in page


@pytest.mark.scenario("ops.server_tasks")
@pytest.mark.parametrize("who", refused("ops.server_tasks"))
def test_everyone_else_is_refused_freeing_disk_space(world, as_, effects, who):
    _agent_answers()
    effects.mark()
    expect_refused(
        as_(who).post(reverse("server_tasks"), {"kind": "free_disk"}), "ops.server_tasks", who
    )
    assert _tasks() == [] and not effects.audit("system.task_requested")


@pytest.mark.scenario("ops.provider_tests")
@pytest.mark.parametrize("who", allowed("ops.provider_tests"))
def test_sysadmin_reads_the_provider_test_history(world, as_, who):
    page = as_(who).get(reverse("provider_checks"))
    assert page.status_code == 200
    assert "<h1>Provider tests</h1>" in page.content.decode()


@pytest.mark.scenario("ops.provider_tests")
@pytest.mark.parametrize("who", refused("ops.provider_tests"))
def test_everyone_else_is_refused_the_provider_test_history(world, as_, who):
    expect_refused(as_(who).get(reverse("provider_checks")), "ops.provider_tests", who)


# --- Incidents (ops_050.yaml) ---------------------------------------------------------------


INCIDENT = {
    "title": "Outgoing email down (persona)",
    "kind": "operational",
    "severity": "sev3",
    "summary": "Provider tests show the relay refusing the key.",
}


def _incidents():
    from core.models import Incident

    with _sys():
        return list(Incident.objects.order_by("id"))


@pytest.mark.scenario("ops.incidents")
@pytest.mark.parametrize("who", [k for k in allowed("ops.incidents") if k != "auditor"])
def test_board_member_or_sysadmin_declares_works_and_closes_an_incident(world, as_, effects, who):
    from core import incidents

    effects.mark()
    assert as_(who).post(reverse("incidents"), INCIDENT).status_code == 302
    (incident,) = _incidents()
    assert (incident.title, incident.kind, incident.severity) == (
        "Outgoing email down (persona)",
        "operational",
        "sev3",
    )
    assert _told(effects) == {*BOARD, "sysadmin"}
    assert all("relay" not in m.body for m in effects.emails)  # never the typed words
    url = reverse("incident_detail", args=[incident.pk])
    worker = _other_board_member(who) if who in BOARD else "treasurer"
    as_(worker).post(url, {"step": "entry", "kind": "action", "text": "Key replaced."})
    assert incident.entries.count() == 1
    response = as_(who).post(
        url,
        {
            "step": "close",
            "breach_assessment": "none",
            "cause": "Key revoked at the provider.",
            "review": "Found within the hour.",
        },
    )
    assert response.status_code == 302 and not incidents.is_open(incident)
    events = [e for e in effects.audit() if e.action.startswith("incident.")]
    assert [(e.action, e.actor_id) for e in events] == [
        ("incident.declared", world.user(who).pk),
        ("incident.entry_added", world.user(worker).pk),
        ("incident.closed", world.user(who).pk),
    ]
    for e in events:
        assert "relay" not in str(e.metadata) and "Key replaced" not in str(e.metadata)


@pytest.mark.scenario("ops.incidents")
@pytest.mark.parametrize("who", ["auditor"])
def test_the_auditor_reads_an_incident_and_is_refused_adding_to_it(world, as_, effects, who):
    as_("sysadmin").post(reverse("incidents"), INCIDENT)
    (incident,) = _incidents()
    url = reverse("incident_detail", args=[incident.pk])
    page = as_(who).get(url).content.decode()
    assert "Outgoing email down (persona)" in page and 'name="step"' not in page
    effects.mark()
    assert as_(who).post(url, {"step": "entry", "kind": "note", "text": "x"}).status_code == 403
    assert as_(who).post(reverse("incidents"), INCIDENT).status_code == 403
    assert incident.entries.count() == 0 and len(_incidents()) == 1
    assert not [e for e in effects.audit() if e.action.startswith("incident.")]


@pytest.mark.scenario("ops.incidents")
@pytest.mark.parametrize("who", refused("ops.incidents"))
def test_everyone_else_is_refused_reading_or_declaring_an_incident(world, as_, effects, who):
    as_("sysadmin").post(reverse("incidents"), INCIDENT)
    (incident,) = _incidents()
    client = as_(who)
    effects.mark()
    expect_refused(client.get(reverse("incidents")), "ops.incidents", who)
    expect_refused(client.get(reverse("incident_detail", args=[incident.pk])), "ops.incidents", who)
    expect_refused(client.post(reverse("incidents"), INCIDENT), "ops.incidents", who)
    assert len(_incidents()) == 1 and not effects.emails
    assert not [e for e in effects.audit() if e.action.startswith("incident.")]


# --- The unified history (ops_050.yaml) -------------------------------------------------------


@pytest.fixture
def sole_owner_request(world):
    """Set-up: the sole owner reports a leaking gutter on their own home."""
    from operations import services

    return services.submit_request(
        lot=world["sole_owner"].lot,
        request_type="maintenance",
        subject="Gutter leaks (persona)",
        description="Back corner.",
        actor=world.user("sole_owner"),
    )


@pytest.mark.scenario("ops.home_history")
@pytest.mark.parametrize("who", allowed("ops.home_history"))
def test_the_owner_and_staff_read_the_sole_owners_home_history(world, as_, sole_owner_request, who):
    page = as_(who).get(reverse("timeline_lot", args=[world["sole_owner"].lot.pk]))
    assert page.status_code == 200
    assert "Gutter leaks (persona)" in page.content.decode()


@pytest.mark.scenario("ops.home_history")
@pytest.mark.parametrize("who", refused("ops.home_history"))
def test_everyone_else_gets_404_for_the_sole_owners_home_history(
    world, as_, sole_owner_request, who
):
    client = as_(who)
    expect_refused(
        client.get(reverse("timeline_lot", args=[world["sole_owner"].lot.pk])),
        "ops.home_history",
        who,
    )
    expect_refused(
        client.get(reverse("timeline_request", args=[sole_owner_request.pk])),
        "ops.home_history",
        who,
    )


@pytest.mark.scenario("ops.home_history")
@pytest.mark.parametrize("who", [*OWNER_LOGINS, "authorized", "view_only"])
def test_each_owner_and_contact_reads_their_own_homes_history(world, as_, who):
    for lot in world[who].lots:
        page = as_(who).get(reverse("timeline_lot", args=[lot.pk]))
        assert page.status_code == 200, lot
        assert lot.street_address in page.content.decode(), lot


@pytest.mark.scenario("ops.home_history")
@pytest.mark.parametrize("who", ["president", "treasurer"])
def test_a_board_members_own_home_history_reads_as_the_homeowners(world, who):
    from core import subject_timeline

    # No page shows the flag itself; the service answers what the page draws.
    own = subject_timeline.for_subject("lot", world[who].lot.pk, world.user(who))
    assert not own.staff  # no audit trail, no internal notes on one's own home
    other = subject_timeline.for_subject("lot", world["sole_owner"].lot.pk, world.user(who))
    assert other.staff


@pytest.mark.scenario("ops.vendor_history")
@pytest.mark.parametrize("who", allowed("ops.vendor_history"))
def test_board_manager_and_auditor_read_a_vendors_history(world, as_, work_order, who):
    _wo, vendor = work_order
    page = as_(who).get(reverse("timeline_vendor", args=[vendor.pk]))
    assert page.status_code == 200
    assert vendor.name in page.content.decode()


@pytest.mark.scenario("ops.vendor_history")
@pytest.mark.parametrize("who", refused("ops.vendor_history"))
def test_everyone_else_is_refused_a_vendors_history(world, as_, work_order, who):
    _wo, vendor = work_order
    expect_refused(
        as_(who).get(reverse("timeline_vendor", args=[vendor.pk])), "ops.vendor_history", who
    )


# --- Dashboards (dashboards_069.yaml, dashboard_hub_057.yaml, dashboard_plain.yaml,
# owner_home_todos_0642.yaml) ----------------------------------------------------------------


def _dashboard(client, mode=None) -> str:
    if mode:
        client.post(reverse("ui_mode"), {"mode": mode, "next": "/"})
    response = client.get(reverse("home"))
    assert response.status_code == 200
    return response.content.decode()


@walks("dashboards.modes", "mode", "board")
@pytest.mark.scenario("dashboards.modes")
@pytest.mark.parametrize("who", allowed("dashboards.modes"))
def test_board_mode_draws_only_the_board_block(world, as_, who):
    html = _dashboard(as_(who), "board")
    assert 'id="zone-board"' in html and 'id="zone-home"' not in html
    assert 'data-testid="plain-tiles"' in html and 'data-testid="owner-balance"' not in html
    # Money at a glance only for those who may see finance (the board, not the ARC).
    assert ('data-testid="money-glance"' in html) is (who in BOARD)


@walks("dashboards.modes", "mode", "home")
@pytest.mark.scenario("dashboards.modes")
@pytest.mark.parametrize("who", allowed("dashboards.modes"))
def test_homeowner_mode_draws_only_their_own_home_and_takes_no_page_away(world, as_, who):
    client = as_(who)
    html = _dashboard(client, "home")
    assert 'id="zone-home"' in html and 'id="zone-board"' not in html
    assert 'data-testid="money-glance"' not in html
    for lot in world[who].lots:
        assert lot.street_address in html
    for address in _addresses_not_of(world, who):
        assert address not in html, address
    # The mode is presentation only (D116): the role's pages still open.
    assert client.get(reverse("board_activity")).status_code == 200


@pytest.mark.scenario("dashboards.modes")
@pytest.mark.parametrize("who", refused("dashboards.modes"))
def test_asking_for_board_mode_adds_no_board_block_for_anyone_else(world, as_, who):
    client = as_(who)
    plain = _dashboard(client)
    html = _dashboard(client, "board")
    assert 'id="zone-board"' not in html and 'data-testid="chip-switch"' not in html
    if who != "manager":  # the manager's own work list is their role's, not a board block
        for gone in ('data-testid="next-steps"', 'data-testid="waiting-on-others"'):
            assert gone not in html
    # The money glance follows the role (the manager has it either way), never the mode.
    glance = 'data-testid="money-glance"'
    assert (glance in html) is (glance in plain) is (who == "manager")


@pytest.mark.scenario("dashboards.modes")
@pytest.mark.parametrize("who", not_applicable("dashboards.modes"))
def test_signed_out_get_the_public_landing_page_with_no_dashboard(world, as_, who):
    response = as_(who).get(reverse("home"))
    html = response.content.decode()
    assert 'id="zone-board"' not in html and 'data-testid="owner-balance"' not in html
    for lot in world.lots.values():
        assert lot.street_address not in html


@pytest.mark.scenario("dashboards.homeowner_home")
@pytest.mark.parametrize("who", allowed("dashboards.homeowner_home"))
def test_homeowner_home_shows_their_own_balance_and_homes_only(world, as_, who):
    from ledger import services as ledger

    html = _dashboard(as_(who), "home" if who in allowed("dashboards.modes") else None)
    balance = html.split('data-testid="owner-balance"', 1)[1].split("</section>", 1)[0]
    for lot in world[who].lots:
        assert lot.street_address in html, lot.street_address
        with _sys():
            owed = ledger.balance(lot.pk)
        assert f"{abs(owed) / 100:,.2f}" in balance, (lot, owed)
    for address in _addresses_not_of(world, who):
        assert address not in html, address
    pay = 'data-testid="owner-pay-now"' in html
    if who == "view_only":
        assert not pay  # a view-only contact never gets Pay now
    if who == "arrears_owner":
        # Money owed comes first in For you to do (online payments are not set up in the
        # persona world, so the step leads to How to pay rather than Pay now).
        todo = html.split('data-testid="what-you-need"', 1)[1].split("</section>", 1)[0]
        assert f"{(3 * P.MONTHLY_CENTS + 2_500) / 100:,.2f}" in todo


@pytest.mark.scenario("dashboards.homeowner_home")
@pytest.mark.parametrize("who", refused("dashboards.homeowner_home"))
def test_no_owner_balance_for_people_without_a_home_on_their_account(world, as_, who):
    html = _dashboard(as_(who))
    assert 'data-testid="owner-balance"' not in html and 'data-testid="owner-pay-now"' not in html
    for address in _addresses_not_of(world, who):
        assert address not in html, address


@pytest.mark.scenario("dashboards.homeowner_home")
@pytest.mark.parametrize("who", ["sole_owner", "two_lots", "arrears_owner", "joint_b"])
def test_for_you_to_do_never_shows_another_homes_request(world, as_, who):
    from operations import services

    # Set-up: joint owner A reports something on the joint home, shared with
    # the household (D184: a private one is joint A's alone).
    services.submit_request(
        lot=world["joint_a"].lot,
        request_type="maintenance",
        subject="Joint home only (persona)",
        description="x",
        share_with_household=True,
        actor=world.user("joint_a"),
    )
    html = _dashboard(as_(who))
    assert ("Joint home only (persona)" in html) is (who == "joint_b")


@pytest.mark.scenario("dashboards.activity")
@pytest.mark.parametrize("who", allowed("dashboards.activity"))
def test_what_happened_shows_each_role_what_it_may_see(world, as_, sole_owner_request, who):
    from core import activity

    response = as_(who).get(reverse("board_activity") + "?range=all")
    assert response.status_code == 200 and "<h1>What happened</h1>" in response.content.decode()
    rows = activity.feed(world.user(who))
    kinds = {r.kind for r in rows}
    # The world's payments (finance.view) and the sole owner's new request (request.manage).
    assert ("money" in kinds) is (who in (*BOARD, "manager", "auditor")), kinds
    assert ("requests" in kinds) is (who in (*BOARD, "manager")), kinds
    if who == "arc_reviewer":
        assert not kinds & {"money", "requests", "people"}
    for row in rows:  # payments only as daily totals, never per home
        if row.kind == "money" and "payment" in row.text.lower():
            assert "Persona Lane" not in row.text


@pytest.mark.scenario("dashboards.activity")
@pytest.mark.parametrize("who", refused("dashboards.activity"))
def test_everyone_else_gets_404_for_what_happened(world, as_, who):
    expect_refused(as_(who).get(reverse("board_activity")), "dashboards.activity", who)


@pytest.mark.scenario("dashboards.activity")
@pytest.mark.parametrize("who", ["auditor"])
def test_the_auditor_starts_on_a_read_only_page_with_their_three_links(world, as_, who):
    html = _dashboard(as_(who))
    card = html.split('data-testid="auditor-start"', 1)[1].split("</section>", 1)[0]
    assert 'data-testid="auditor-readonly"' in card
    for name in ("audit_exports", "reports", "general_ledger"):
        assert f'href="{reverse(name)}"' in card
        assert as_(who).get(reverse(name)).status_code == 200, name
    for gone in ("next-steps", "waiting-on-others", "plain-tiles"):
        assert gone not in html


SEES_SENT = (*P.BOARD, "manager", "auditor")


@pytest.mark.scenario("dashboards.activity")
@pytest.mark.parametrize(
    "who",
    [*SEES_SENT, "arc_reviewer", "sole_owner", "tenant", "view_only", "former_owner", "sysadmin"],
)
def test_who_was_emailed_and_what_about_is_listed_for_the_board(world, as_, effects, settings, who):
    """D-SENT-LIST: a notice to an owner is listed with its subject (not for the auditor) and
    the owner's name; a board notification's subject only for those it went to; owners never open the list."""
    from django.core.mail import send_mail

    from comms.notify import mail_board
    from core.email import signin_mail

    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    owner = world["sole_owner"].email
    send_mail("Pond path closed (persona)", "The text", None, [owner])
    mail_board([world["president"].email], subject="Lien on a home (persona)", body="x")
    with signin_mail():
        send_mail("Your code is 482913", "x", None, [owner])
    response = as_(who).get(reverse("sends"))
    if who not in SEES_SENT:
        assert response.status_code == 403
        assert effects.audit("list.exported") == []
        assert as_(who).get(reverse("sends") + "?export=csv").status_code == 403
        assert effects.audit("list.exported") == []  # nothing left the portal
        return
    html = response.content.decode()
    # An email that names no record: the auditor sees that it went, not its subject.
    assert ("Pond path closed (persona)" in html) is (who != "auditor")
    assert world["sole_owner"].person.display_name in html
    assert owner not in html and "The text" not in html and "482913" not in html
    assert ("Lien on a home (persona)" in html) is (who == "president")


# --- The board digest (dashboard_digest_effort_049.yaml) -----------------------------------


def _choose_digest(as_, who, mode):
    return as_(who).post(
        reverse("my_profile"),
        {"section": "prefs", "weekly_digest": "now", "board_email_mode": mode},
    )


def _board_mail(world, who):
    """Board mail as every feature sends it (comms.notify.mail_board; no page sends it)."""
    from comms.notify import mail_board

    email = world[who].email
    mail_board([email], subject="Renewals coming up (persona)", body="Open the renewals.")
    mail_board([email], subject="Vendor papers (persona)", body="x", area="Vendors")


def _held(world, who) -> int:
    from comms.models import BoardDigestItem

    with _sys():
        return BoardDigestItem.objects.filter(user=world.user(who)).count()


@walks("dashboards.board_digest", "board_email_mode", "now")
@pytest.mark.scenario("dashboards.board_digest")
@pytest.mark.parametrize("who", allowed("dashboards.board_digest"))
def test_on_immediately_board_mail_is_sent_at_once(world, as_, effects, who):
    page = as_(who).get(reverse("my_profile")).content.decode()
    assert 'name="board_email_mode"' in page  # the choice, Immediately by default
    effects.mark()
    _board_mail(world, who)
    subjects = sorted(m.subject for m in effects.emailed(who))
    assert len(subjects) == 2, subjects
    assert subjects[0].endswith("Renewals coming up (persona)"), subjects
    assert subjects[1].endswith("Vendor papers (persona)"), subjects
    assert _held(world, who) == 0


@walks("dashboards.board_digest", "board_email_mode", "daily")
@walks("dashboards.board_digest", "board_email_mode", "weekly")
@pytest.mark.scenario("dashboards.board_digest")
@pytest.mark.parametrize(
    ("who", "mode"),
    [(k, m) for k in allowed("dashboards.board_digest") for m in ("daily", "weekly")],
)
def test_a_digest_holds_board_mail_until_its_own_run(world, as_, effects, who, mode):
    from comms import board_digest
    from comms.notify import send_now
    from community.models import ContactProfile

    assert _choose_digest(as_, who, mode).status_code == 302
    with _sys():
        assert ContactProfile.objects.get(person=world[who].person).board_email_mode == mode
    effects.mark()
    _board_mail(world, who)
    assert not effects.emailed(who) and _held(world, who) == 2
    # Mail about the person's own matters is never held.
    send_now([world[who].email], subject="Your statement (persona)", body="x")
    assert [m.subject for m in effects.emailed(who)] == ["Your statement (persona)"]
    # The other frequency's run (the worker's job) leaves it waiting.
    effects.mark()
    board_digest.send_digests("weekly" if mode == "daily" else "daily")
    assert not effects.emailed(who) and _held(world, who) == 2
    board_digest.send_digests(mode)
    (digest,) = effects.emailed(who)
    assert mode in digest.subject.lower() and "digest" in digest.subject.lower()
    assert "2 board updates in 2 areas" in digest.body and "Vendors (1)" in digest.body
    assert "unsubscribe" not in digest.body.lower() and _held(world, who) == 0


@pytest.mark.scenario("dashboards.board_digest")
@pytest.mark.parametrize("who", refused("dashboards.board_digest"))
def test_everyone_else_has_no_digest_choice_and_a_forged_one_changes_nothing(world, as_, who):
    from community.models import ContactProfile

    client = as_(who)
    page = client.get(reverse("my_profile"))
    if who in NO_SESSION:
        expect_refused(page, "dashboards.board_digest", who)
    else:
        assert page.status_code == 200
        assert 'name="board_email_mode"' not in page.content.decode()
    _choose_digest(as_, who, "daily")
    person = world[who].person
    if person is not None:
        with _sys():
            profile = ContactProfile.objects.filter(person=person).first()
        assert profile is None or profile.board_email_mode == "now"


# --- Owner help (owner_help.yaml) ----------------------------------------------------------


@pytest.mark.scenario("help.getting_started")
@pytest.mark.parametrize("who", allowed("help.getting_started"))
def test_getting_started_lists_the_steps_for_the_persons_role(world, as_, who):
    from community import checklist

    page = as_(who).get(reverse("getting_started"))
    assert page.status_code == 200
    keys = [s.key for s in checklist.steps(world.user(who))]
    if who == "sysadmin":
        # The sysadmin's own first steps: sign-in and the server, no owner steps.
        assert "sys_tasks" in keys and not {"notices", "statements"} & set(keys), keys
    elif who in ("authorized", "view_only"):
        assert "statements" in keys and "notices" not in keys, keys
    elif who == "tenant":
        assert {"signin", "contact", "documents", "board", "ask"} <= set(keys)
        assert not {"statements", "notices"} & set(keys), keys
    else:
        assert keys[:3] == ["signin", "contact", "notices"], keys
        assert {"statements", "documents", "board", "ask"} <= set(keys)


@pytest.mark.scenario("help.getting_started")
@pytest.mark.parametrize("who", refused("help.getting_started"))
def test_people_without_a_home_are_refused_getting_started(world, as_, who):
    expect_refused(as_(who).get(reverse("getting_started")), "help.getting_started", who)


@pytest.mark.scenario("help.board_text")
@pytest.mark.parametrize("who", allowed("help.board_text"))
def test_board_member_saves_the_boards_words_on_a_help_page(world, as_, effects, who):
    from community.models import HelpText

    body = "<script>alert(1)</script> Pay by the **first** of the month."
    response = as_(who).post(reverse("help_text_save", args=["paying"]), {"body": body})
    assert response.status_code == 302
    with _sys():
        (saved,) = HelpText.objects.filter(topic="paying")
    assert saved.body == body
    (event,) = effects.audit("help.text_saved")
    assert event.actor_id == world.user(who).pk
    assert event.metadata["topic"] == "paying" and "first" not in str(event.metadata)
    for reader in ("sole_owner", "authorized", "view_only"):
        page = as_(reader).get(reverse("help_topic", args=["paying"])).content.decode()
        assert "<strong>first</strong>" in page and "<script>alert(1)" not in page, reader
    with _sys(), pytest.raises(Exception):  # noqa: B017 - AppendOnlyError
        HelpText.objects.filter(topic="paying").update(body="changed")
    with _sys():
        assert HelpText.objects.get(pk=saved.pk).body == body  # unchanged


@pytest.mark.scenario("help.board_text")
@pytest.mark.parametrize("who", refused("help.board_text"))
def test_everyone_else_is_refused_saving_help_text(world, as_, effects, who):
    from community.models import HelpText

    expect_refused(
        as_(who).post(reverse("help_text_save", args=["paying"]), {"body": "Mine"}),
        "help.board_text",
        who,
    )
    with _sys():
        assert not HelpText.objects.exists()
    assert not effects.audit("help.text_saved")


# They may not raise a request: Ask the board says what to do instead.
ASK_EXPLAINED = ("view_only", "manager", "auditor", "sysadmin", "former_owner")


@pytest.mark.scenario("help.ask_board")
@pytest.mark.parametrize("who", allowed("help.ask_board"))
def test_ask_the_board_opens_a_request_or_says_what_to_do(world, as_, who):
    response = as_(who).get(reverse("ask_board"))
    if who in ASK_EXPLAINED:
        assert response.status_code == 200
        assert "<h1>Ask the board</h1>" in response.content.decode()
        return
    assert response.status_code == 302
    assert response["Location"] == reverse("requests") + "?mine=1&new=1#new-request"
    assert 'id="new-request" open' in as_(who).get(response["Location"]).content.decode()


@pytest.mark.scenario("help.ask_board")
@pytest.mark.parametrize("who", refused("help.ask_board"))
def test_help_pages_send_signed_out_visitors_away(world, as_, who):
    for name, args in (
        ("ask_board", []),
        ("help", []),
        ("welcome", []),
        ("getting_started", []),
        ("help_topic", ["paying"]),
    ):
        expect_refused(as_(who).get(reverse(name, args=args)), "help.ask_board", who)


# --- My profile: the whole home address (ops_0650.yaml) ------------------------------------


TOWN = "Exampletown, PA 00000"  # fictional


@pytest.fixture
def town_line(world):
    """Set-up: the community's town line (the setup wizard's community step sets it)."""
    from community.models import CommunityProfile

    CommunityProfile.get()
    with _sys():
        CommunityProfile.objects.filter(pk=1).update(home_town_line=TOWN)


def _mailing(client) -> str:
    import html

    page = html.unescape(client.get(reverse("my_profile")).content.decode())
    section = page[page.index('id="mailing"') :]
    return section[: section.index('id="choices"')]


@pytest.mark.scenario("people.profile_home_address")
@pytest.mark.parametrize("who", allowed("people.profile_home_address"))
def test_owner_is_offered_their_own_home_with_the_town_line(world, as_, town_line, who):
    section = _mailing(as_(who))
    offered = [lot for lot in world[who].lots if f"{lot.street_address}, {TOWN}" in section]
    # Every current home is offered (D183, 0.86.0): an owner of two homes gets one
    # option each, with its address; a household member their household's home.
    assert offered == world[who].lots, [lot.street_address for lot in world[who].lots]
    owned = {lot.street_address for lot in world[who].lots}
    for address in _addresses_not_of(world, who):
        assert address not in section or address in owned, address


@pytest.mark.scenario("people.profile_home_address")
@pytest.mark.parametrize(
    "who", [k for k in not_applicable("people.profile_home_address") if k in SIGNED_IN]
)
def test_no_home_address_is_offered_to_someone_not_on_a_deed(world, as_, town_line, who):
    section = _mailing(as_(who))
    assert TOWN not in section
    for lot in world.lots.values():
        assert lot.street_address not in section


@pytest.mark.scenario("people.profile_home_address")
@pytest.mark.parametrize("who", refused("people.profile_home_address"))
def test_my_profile_sends_signed_out_visitors_away(world, as_, who):
    expect_refused(as_(who).get(reverse("my_profile")), "people.profile_home_address", who)


# --- Settings variants (matrix.VARIANTS, walked with variants.cases) ----------------------


@pytest.mark.scenario("ops.work_order_send", persona="president")
@variants.cases("ops.work_order_send", group=0)
def test_the_work_orders_switch_decides_whether_a_work_order_can_be_sent(
    world, as_, effects, work_order, variant
):
    wo, _vendor = work_order
    effects.mark()
    client = as_("president")
    response = client.post(reverse("work_order_send", args=[wo.pk]))
    if variant.on("feature:work_orders"):
        assert response.status_code == 302
        (sent,) = _sends()
        assert sent.work_order_id == wo.pk
        assert [m.to for m in effects.emails] == [[VENDOR_EMAIL]]
        assert client.get(reverse("work_order_pdf", args=[wo.pk])).status_code == 200
    else:
        # Every page of a switched-off feature answers 404 (B084 fix: the send, the PDF
        # preview and the files were outside the switch).
        assert response.status_code == 404
        for name in ("work_order_detail", "work_order_pdf"):
            assert client.get(reverse(name, args=[wo.pk])).status_code == 404, name
        assert _sends() == [] and effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("vendors.w9_record", persona="manager")
@variants.cases("vendors.w9_record", group=0)
def test_the_vendor_onboarding_switch_decides_how_a_missing_w9_is_handled(
    world, as_, effects, older_vendor, variant
):
    from core.my_items import items_for
    from operations.models import OnboardingRound

    _invoice(world, older_vendor, state="approved")
    effects.mark()
    client = as_("manager")
    response = client.post(reverse("vendor_onboarding_w9", args=[older_vendor.pk]), _w9_form())
    items = [i for i in items_for(world.user("manager")) if i.title.startswith("Request W-9")]
    with _sys():
        rounds = list(OnboardingRound.objects.filter(vendor=older_vendor))
    if variant.on("feature:vendor_onboarding"):
        # Recorded for the board to approve, so the Request W-9 item is done.
        assert response.status_code == 302 and len(rounds) == 1 and items == []
        assert effects.audit("vendor.w9_recorded")
    else:
        # The W-9 pages are gone; the item opens the vendor's own record instead.
        assert response.status_code == 404 and rounds == []
        (item,) = items
        assert item.url == reverse("vendor_detail", args=[older_vendor.pk])
        assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("vendors.reviews_write", persona="sole_owner")
@variants.cases("vendors.reviews_write")
def test_the_vendor_reviews_switch_decides_whether_reviews_exist_at_all(
    world, as_, effects, variant
):
    from community import vendor_reviews as svc

    svc.ensure_default_trades()  # a migrated test database may lack the seeded rows
    effects.mark()
    client = as_("sole_owner")
    home = client.get(reverse("home")).content.decode()
    if variant.on("feature:vendor_reviews"):
        review = _write_review_on_the_page(world, as_, "sole_owner")
        assert review.state == "pending" and effects.audit("vendor_review.submitted")
        assert client.get(reverse("vendor_reviews")).status_code == 200
    else:
        for name in ("vendor_reviews", "vendor_review_write", "vendor_review_mine"):
            assert client.get(reverse(name)).status_code == 404, name
        assert as_("president").get(reverse("vendor_review_moderation")).status_code == 404
        posted = client.post(reverse("vendor_review_write"), {"new": "1", "name": "X"})
        assert posted.status_code == 404
        assert f'href="{reverse("vendor_reviews")}"' not in home
        assert _reviews() == [] and effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("vendors.1099_list", persona="treasurer")
@variants.cases("vendors.1099_list", group=0)
def test_the_1099_threshold_rule_decides_which_vendors_are_listed(world, as_, effects, variant):
    _paid_vendor(world, 200_000)
    _paid_vendor(world, 60_000, name="Small Job (fictional)")
    year = timezone.localdate().year - 1
    names = sorted(r["Recipient Name"] for r in _filing_rows(as_("treasurer"), year))
    if variant["rule:accounting.1099_threshold_cents"] == "60000":
        assert names == ["Mowing Crew (fictional) LLC", "Small Job (fictional) LLC"]
    else:
        assert names == ["Mowing Crew (fictional) LLC"]


@pytest.mark.scenario("help.getting_started", persona="sole_owner")
@variants.cases("help.getting_started", group=0)
def test_the_help_switch_decides_whether_help_pages_exist_and_ask_the_board_stays(
    world, as_, effects, variant
):
    client = as_("sole_owner")
    effects.mark()
    pages = [
        client.get(reverse(name, args=args)).status_code
        for name, args in (("help", []), ("getting_started", []), ("help_topic", ["paying"]))
    ]
    if variant.on("feature:owner_help"):
        assert pages == [200, 200, 200]
    else:
        assert pages == [404, 404, 404]
        assert 'data-testid="checklist-links"' not in _dashboard(client)
    # Ask the board is not a help page: it opens a new request either way.
    ask = client.get(reverse("ask_board"))
    assert ask.status_code == 302 and ask["Location"].startswith(reverse("requests"))
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("vendors.w9_record", persona="president")
@variants.cases("vendors.w9_record", group=1)
def test_the_security_level_decides_how_many_board_members_approve_a_w9(
    world, as_, effects, older_vendor, variant
):
    from operations import vendor_onboarding as vo
    from operations.models import OnboardingRound

    as_("manager").post(reverse("vendor_onboarding_w9", args=[older_vendor.pk]), _w9_form())
    with _sys():
        rnd = OnboardingRound.objects.get(vendor=older_vendor)
    effects.mark()
    approvers = _approve_on_the_page(as_, rnd, skip="manager")
    want = 2 if variant["security_level"] == "high" else 1  # D111
    assert vo.approvals_needed() == want and len(approvers) == want, approvers
    assert vo.w9_on_file(older_vendor)
    decided = effects.audit("vendor.onboarding_decided")
    assert [e.actor_id for e in decided] == [world.user(k).pk for k in approvers]


@pytest.mark.scenario("vendors.w9_record", persona="president")
@variants.cases("vendors.w9_record", group=2)
def test_in_setup_mode_the_board_member_who_recorded_a_w9_may_approve_it_alone(
    world, as_, effects, older_vendor, variant, monkeypatch
):
    before_0870(monkeypatch, "vendor.activate")
    from operations import vendor_onboarding as vo
    from operations.models import OnboardingRound, RoundStatus

    as_("president").post(reverse("vendor_onboarding_w9", args=[older_vendor.pk]), _w9_form())
    with _sys():
        rnd = OnboardingRound.objects.get(vendor=older_vendor)
    effects.mark()
    as_("president").post(reverse("vendor_onboarding_action", args=[rnd.pk, "approve"]), _seen(rnd))
    rnd.refresh_from_db()
    if variant.on("setup_mode"):
        # D112: one board member with a fresh second factor completes it, recorded as alone.
        assert rnd.status == RoundStatus.APPROVED and vo.w9_on_file(older_vendor)
        (decided,) = effects.audit("vendor.onboarding_decided")
        assert decided.actor_id == world.user("president").pk
    else:
        assert rnd.status == RoundStatus.SUBMITTED and not vo.w9_on_file(older_vendor)
        assert not effects.audit("vendor.onboarding_decided")
        assert effects.nothing_changed(), effects.changes()


def _steps(world, who) -> list[str]:
    from community import checklist

    return [s.key for s in checklist.steps(world.user(who))]


@pytest.mark.scenario("help.getting_started", persona="sole_owner")
@variants.cases("help.getting_started", group=1)
def test_the_texts_switch_decides_the_optional_texts_step(world, as_, variant):
    page = as_("sole_owner").get(reverse("getting_started"))
    assert page.status_code == 200
    assert ("texts" in _steps(world, "sole_owner")) is variant.on("feature:sms")
    # Tenants can get urgent notices too (owner 2026-12-24).
    assert ("texts" in _steps(world, "tenant")) is variant.on("feature:sms")


@pytest.mark.scenario("help.getting_started", persona="sole_owner")
@variants.cases("help.getting_started", group=2)
def test_the_autopay_switch_decides_the_optional_autopay_step(world, as_, variant):
    page = as_("sole_owner").get(reverse("getting_started"))
    assert page.status_code == 200
    assert ("autopay" in _steps(world, "sole_owner")) is variant.on("feature:autopay")
    assert "autopay" not in _steps(world, "view_only")  # cannot pay


@pytest.mark.scenario("help.getting_started", persona="sole_owner")
@variants.cases("help.getting_started", group=3)
def test_the_consent_rule_decides_the_notices_step(world, as_, variant):
    page = as_("sole_owner").get(reverse("getting_started"))
    assert page.status_code == 200
    required = variant["rule:notices.electronic_consent_required"] == "true"
    assert ("notices" in _steps(world, "sole_owner")) is required


# --- Guards: every persona decided, every variant state walked ------------------------------


def test_every_persona_is_decided_for_every_function():
    for function, decisions in OUTCOMES.items():
        assert set(decisions) == set(P.KEYS), function
        for key, decision in decisions.items():
            ok = decision == "allowed" or decision.startswith("n/a: ")
            ok = ok or decision in ("refused 403", "refused 404", "refused away", "refused hidden")
            assert ok, (
                function,
                key,
                decision,
            )
        # The coverage matrix walks every persona for these functions, and its decision
        # refuses exactly the personas this file refuses (or reaches nothing for).
        assert function in matrix.BY_KEY, function
        assert set(matrix.BY_KEY[function].who) == set(P.KEYS), function
        not_allowed = {k for k, d in decisions.items() if d != "allowed"}
        assert set(matrix.DECISIONS[function].refused) == not_allowed, function


def test_every_local_variant_state_is_walked():
    declared = {
        (function, setting, state)
        for function, settings in LOCAL_VARIANTS.items()
        for setting, states in settings.items()
        for state in states
    }
    assert declared - _WALKED == set()
