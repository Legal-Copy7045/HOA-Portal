"""Operations and vendors as every persona (B084, area ops/vendors): Send
Work Order to Vendor in both modes, vendor tax forms (W-9 and the 1099
list), community vendor reviews, background runs, server tasks (restart,
restore), incidents, the unified history, the dashboards in each mode, the
board digest, owner help and My profile's home address.

Every persona signs in through the real pages (``as_``); the people who may
do a step succeed with the records, emails, PDFs and audit rows the feature
promises, and everyone else is refused as the permission map says (403, or
404 for data out of their scope; anonymous visitors and the vendor go to
sign in). Fictional data only: the vendor addresses are on example domains
and the taxpayer numbers are the last four digits of nothing."""

from __future__ import annotations

import csv as _csv
import datetime
import io
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

BOARD = P.BOARD
# Signed-in personas outside the board and the manager (the work-order and
# vendor pages are theirs alone).
NOT_STAFF = (
    "auditor",
    "sysadmin",
    "arc_reviewer",
    "committee_chair",
    "sole_owner",
    "joint_a",
    "phone_only",
    "tenant",
    "authorized",
    "view_only",
    "former_owner",
    "buyer",
)
SIGNED_OUT = ("anonymous", "vendor")


def _sys(note="persona ops"):
    from core.scoping import system_access

    return system_access(note)


def _signin_redirect(response) -> bool:
    return response.status_code == 302 and response["Location"].startswith(reverse("account_login"))


def _pdf_text(data: bytes) -> str:
    from core.tests.pdftext import pdf_text

    return pdf_text(data)


# --- Work orders: Send Work Order to Vendor (work_order_send.yaml, workorders_060.yaml) -----


def _work_order(world, *, lot_key="sole_owner", requester="sole_owner", email=True):
    """An owner's maintenance report on their own home, made a work order by
    the manager, with a vendor chosen (fictional, example domain)."""
    from operations import services

    manager = world.user("manager")
    vendor = services.save_vendor(
        name="Persona Fence Co (fictional)",
        contact_name="Sam Example",
        email="jobs@fence.example" if email else "",
        actor=manager,
    )
    req = services.submit_request(
        lot=world[lot_key].lot if lot_key in world.personas else world.lots[lot_key],
        request_type="maintenance",
        subject="Broken fence rail (persona)",
        description="Two rails down along the path.",
        actor=world.user(requester),
    )
    wo = services.request_to_work_order(req, actor=manager)
    services.set_work_order_vendor(wo, vendor, actor=manager)
    return wo, vendor


def _sends():
    from operations.models import WorkOrderSend

    with _sys():
        return list(WorkOrderSend.objects.order_by("id"))


@pytest.mark.scenario("ops.work_order_send")
@pytest.mark.parametrize("who", [*BOARD, "manager"])
def test_board_and_manager_send_a_request_for_quote(world, as_, effects, who):
    wo, vendor = _work_order(world)
    effects.mark()
    response = as_(who).post(reverse("work_order_send", args=[wo.pk]))
    assert response.status_code == 302
    (message,) = effects.emailed("jobs@fence.example")
    assert f"Request for quote WO-{wo.pk}" in message.subject
    assert message.to == ["jobs@fence.example"]
    # Never the homeowner: the vendor gets the work, not the owner's mailbox.
    assert not effects.emailed("sole_owner")
    name, data, kind = message.attachments[0]
    assert (name, kind) == (f"request-for-quote-WO-{wo.pk}.pdf", "application/pdf")
    text = _pdf_text(data)
    assert "Request for quote" in text and f"WO-{wo.pk}" in text
    assert "Broken fence rail (persona)" in text
    assert "Do not start work until you receive an authorized work order." in text
    assert world["sole_owner"].person.display_name not in text  # no owner name unless ticked
    (sent,) = _sends()
    assert (sent.mode, sent.vendor_id, sent.included_owner_contact) == ("rfq", vendor.pk, False)
    assert sent.sent_by_role == ("manager" if who == "manager" else "board member")
    (event,) = effects.audit("work_order.sent_to_vendor")
    assert event.metadata["mode"] == "rfq" and "@" not in str(event.metadata)
    page = as_(who).get(reverse("work_order_detail", args=[wo.pk])).content.decode()
    assert f"Request for quote sent to {vendor.name}" in page


@pytest.mark.scenario("ops.work_order_send")
@pytest.mark.parametrize("who", ["treasurer", "manager"])
def test_an_approved_estimate_makes_the_authorized_work_order(world, as_, effects, who):
    from operations import spending
    from operations.demo_files import sample_pdf

    wo, _vendor = _work_order(world)
    estimate = spending.record_estimate(
        wo,
        amount_cents=125_000,
        quote=sample_pdf("fence-quote.pdf"),
        note="Q-2041",
        actor=world.user("manager"),
    )
    # The manager enters the quote; a board member approves it (D150).
    spending.approve_estimate(estimate, actor=world.user("secretary"))
    effects.mark()
    as_(who).post(reverse("work_order_send", args=[wo.pk]))
    (message,) = effects.emailed("jobs@fence.example")
    assert f"Work order WO-{wo.pk}" in message.subject and "authorized" in message.subject
    names = [a[0] for a in message.attachments]
    assert names[0] == f"work-order-WO-{wo.pk}.pdf"
    assert any(n.endswith(".pdf") and "fence-quote" in n for n in names[1:]), names
    text = _pdf_text(message.attachments[0][1])
    assert "Authorized amount: $1,250.00 (not to exceed)" in text
    (sent,) = _sends()
    assert sent.mode == "authorized" and sent.estimate_id == estimate.pk
    (event,) = effects.audit("work_order.sent_to_vendor")
    assert event.metadata["estimate_id"] == estimate.pk and event.metadata["quote_attached"]


@pytest.mark.scenario("ops.work_order_send")
@pytest.mark.parametrize("who", ["manager"])
def test_the_manager_never_approves_the_estimate(world, who):
    from operations import spending
    from operations.demo_files import sample_pdf

    wo, _vendor = _work_order(world)
    estimate = spending.record_estimate(
        wo, amount_cents=50_000, quote=sample_pdf("q.pdf"), actor=world.user(who)
    )
    with pytest.raises(Exception):  # noqa: B017 - PermissionDenied or SpendingError
        spending.approve_estimate(estimate, actor=world.user(who))
    from operations import work_order_send as wos

    assert wos.send_plan(wo).mode == wos.RFQ


@pytest.mark.scenario("ops.work_order_send")
@pytest.mark.parametrize("who", ["president", "treasurer", "director"])
def test_a_board_member_never_sends_their_own_homes_work_order(world, as_, effects, who):
    from operations import work_order_send as wos

    # The director joined the long-time owner's deed as joint owner today: their own matter too.
    lot_key = "demo_join" if who == "director" else who
    wo, _vendor = _work_order(world, lot_key=lot_key, requester=who)
    effects.mark()
    response = as_(who).post(reverse("work_order_send", args=[wo.pk]))
    assert response.status_code == 302  # back to the page with the reason
    assert not effects.emailed("jobs@fence.example") and _sends() == []
    assert effects.audit("policy.own_matter_refused")
    # Another board member sends it.
    other = "secretary"
    wos.send_to_vendor(wo, actor=world.user(other))
    assert len(_sends()) == 1


@pytest.mark.scenario("ops.work_order_send")
@pytest.mark.parametrize("who", NOT_STAFF)
def test_nobody_else_sends_or_previews_a_work_order(world, as_, effects, who):
    wo, _vendor = _work_order(world)
    effects.mark()
    client = as_(who)
    assert client.post(reverse("work_order_send", args=[wo.pk])).status_code in (403, 404)
    assert client.get(reverse("work_order_pdf", args=[wo.pk])).status_code in (403, 404)
    detail = client.get(reverse("work_order_detail", args=[wo.pk]))
    if who == "auditor":
        # The auditor reads the books (finance.view) but sends nothing.
        assert detail.status_code == 200
        assert reverse("work_order_send", args=[wo.pk]) not in detail.content.decode()
    else:
        assert detail.status_code in (403, 404)
    assert not effects.emails and _sends() == []


@pytest.mark.scenario("ops.work_order_send")
@pytest.mark.parametrize("who", SIGNED_OUT)
def test_signed_out_visitors_and_the_vendor_go_to_sign_in(world, as_, effects, who):
    wo, _vendor = _work_order(world)
    effects.mark()
    assert _signin_redirect(as_(who).post(reverse("work_order_send", args=[wo.pk])))
    assert _signin_redirect(as_(who).get(reverse("work_order_pdf", args=[wo.pk])))
    assert not effects.emails and _sends() == []


@pytest.mark.scenario("ops.work_order_send")
@pytest.mark.parametrize("who", ["manager", "director"])
def test_a_typed_address_is_saved_only_when_ticked_and_sends_are_append_only(
    world, as_, effects, who
):
    from core.append_only import AppendOnlyError
    from operations.models import Vendor

    wo, vendor = _work_order(world, email=False)
    page = as_(who).get(reverse("work_order_detail", args=[wo.pk])).content.decode()
    assert f"No email on record for {vendor.name}" in page
    effects.mark()
    as_(who).post(
        reverse("work_order_send", args=[wo.pk]),
        {"to_address": "roof@roofing.example", "save_email": "1"},
    )
    assert effects.emailed("roof@roofing.example")
    with _sys():
        assert Vendor.objects.get(pk=vendor.pk).email == "roof@roofing.example"
    (sent,) = _sends()
    assert sent.typed_address and sent.saved_to_vendor
    assert effects.audit("vendor.saved")
    with pytest.raises(AppendOnlyError):
        sent.delete()
    # A one-off different address never replaces the email on record.
    as_(who).post(
        reverse("work_order_send", args=[wo.pk]),
        {"to_address": "other@roofing.example", "save_email": "1"},
    )
    with _sys():
        assert Vendor.objects.get(pk=vendor.pk).email == "roof@roofing.example"
    assert len(_sends()) == 1


# --- Vendor tax forms: W-9 and the 1099 list (vendor_tax_forms.yaml) ---------------------


@pytest.fixture
def vendor_keys(settings):
    from operations.tests.vendor_helpers import enable

    enable(settings)


def _older_vendor(name="Hedge Helpers (fictional)"):
    from operations.models import Vendor

    with _sys():
        return Vendor.objects.create(
            name=name, email="hedge@vendor.example", active=True, w9_on_file=False
        )


def _w9_post(**extra):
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


def _approve_round(world, rnd, *, skip):
    """As many board approvals as the security level needs (D111), never by
    the person who recorded it."""
    from operations import vendor_onboarding as vo
    from operations.models import RoundStatus

    for key in BOARD:
        if key == skip:
            continue
        rnd.refresh_from_db()
        if rnd.status != RoundStatus.SUBMITTED:
            return
        vo.approve(rnd, actor=world.user(key))


@pytest.mark.scenario("vendors.w9")
@pytest.mark.parametrize("who", ["manager", "president", "treasurer"])
def test_a_received_w9_is_recorded_then_approved_by_other_board_members(
    world, as_, effects, vendor_keys, who
):
    from operations import vendor_onboarding as vo
    from operations.models import OnboardingRound, RoundMode, RoundStatus, VendorProfile

    vendor = _older_vendor()
    effects.mark()
    response = as_(who).post(reverse("vendor_onboarding_w9", args=[vendor.pk]), _w9_post())
    assert response.status_code == 302
    with _sys():
        rnd = OnboardingRound.objects.get(vendor=vendor)
    assert (rnd.mode, rnd.items, rnd.status) == (RoundMode.UPDATE, ["w9"], RoundStatus.SUBMITTED)
    (event,) = effects.audit("vendor.w9_recorded")
    assert event.actor_id == world.user(who).pk and "0002" not in str(event.metadata)
    assert not vo.w9_on_file(vendor)  # not until the board approves
    # Whoever records it never approves it.
    assert vo.approval_refusal(rnd, world.user(who)) is not None
    _approve_round(world, rnd, skip=who)
    assert vo.w9_on_file(vendor)
    with _sys():
        profile = VendorProfile.objects.get(vendor=vendor)
    assert (profile.tin_type, profile.tin_last4) == ("ssn", "0002")  # never the whole number


@pytest.mark.scenario("vendors.w9")
@pytest.mark.parametrize("who", NOT_STAFF)
def test_nobody_else_records_a_w9(world, as_, effects, vendor_keys, who):
    from operations.models import OnboardingRound

    vendor = _older_vendor()
    response = as_(who).post(reverse("vendor_onboarding_w9", args=[vendor.pk]), _w9_post())
    assert response.status_code in (403, 404)
    with _sys():
        assert not OnboardingRound.objects.filter(vendor=vendor).exists()
    assert not effects.audit("vendor.w9_recorded")


@pytest.mark.scenario("vendors.w9")
@pytest.mark.parametrize("who", SIGNED_OUT)
def test_the_w9_page_needs_sign_in(world, as_, vendor_keys, who):
    vendor = _older_vendor()
    assert _signin_redirect(
        as_(who).post(reverse("vendor_onboarding_w9", args=[vendor.pk]), _w9_post())
    )
    assert _signin_redirect(as_(who).get(reverse("vendor_onboarding_vendor", args=[vendor.pk])))


def _onboarded(world):
    """A vendor invited by the manager who filled in the public form (W-9
    included), approved by the board."""
    from operations import vendor_onboarding as vo
    from operations.models import Vendor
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
    _approve_round(world, rnd, skip="")
    with _sys():
        return Vendor.objects.get(pk=vendor.pk), rnd


@pytest.mark.scenario("vendors.w9")
@pytest.mark.parametrize("who", [*BOARD, "manager", "auditor", "sole_owner", "tenant"])
def test_the_masked_number_and_the_w9_file_are_the_boards_only(
    world, as_, effects, vendor_keys, who
):
    from operations.models import VendorFile
    from operations.tests.vendor_helpers import FAKE_W9

    vendor, rnd = _onboarded(world)
    with _sys():
        w9 = VendorFile.objects.get(round=rnd, kind="w9")
    client = as_(who)
    page = client.get(reverse("vendor_onboarding_vendor", args=[vendor.pk]))
    opened = client.get(reverse("vendor_onboarding_file", args=[rnd.pk, w9.pk]))
    if who in BOARD:
        assert "EIN ••-•••0001" in page.content.decode()
        assert opened.status_code == 200 and opened.content == FAKE_W9
        (event,) = effects.audit("vendor.w9_viewed")
        assert event.actor_id == world.user(who).pk and "0001" not in str(event.metadata)
    elif who == "manager":
        text = page.content.decode()
        assert page.status_code == 200 and "•••0001" not in text
        assert opened.status_code == 403
    else:
        assert page.status_code in (403, 404) and opened.status_code in (403, 404)
        assert not effects.audit("vendor.w9_viewed")


def _invoice(world, vendor, state="approved", cents=50_000):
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


@pytest.mark.scenario("vendors.w9")
@pytest.mark.parametrize("who", ["manager", "treasurer"])
def test_a_missing_w9_asks_for_one_and_the_vendor_answers_on_the_public_form(
    world, as_, effects, vendor_keys, client_factory, who
):
    from core.my_items import items_for
    from operations.models import OnboardingRound
    from operations.tests.vendor_helpers import send_open_link

    vendor = _older_vendor()
    inv = _invoice(world, vendor)
    title = f"Request W-9 from {vendor.name}"
    page = as_(who).get(reverse("invoice_detail", args=[inv.pk])).content.decode()
    assert "invoice-w9-warning" in page and "Request W-9" in page
    for key in ("manager", "treasurer", "president"):
        assert title in [i.title for i in items_for(world.user(key))], key
    for key in ("sole_owner", "auditor", "sysadmin", "tenant"):
        assert title not in [i.title for i in items_for(world.user(key))], key
    effects.mark()
    response = as_(who).post(
        reverse("vendor_onboarding_vendor_action", args=[vendor.pk, "request_w9"])
    )
    assert response.status_code == 302
    with _sys():
        rnd = OnboardingRound.objects.get(vendor=vendor)
    assert rnd.items == ["w9"]
    token = send_open_link(rnd)
    (mail,) = effects.emailed("hedge@vendor.example")
    assert "/vendor-form/start/" in mail.body
    # The vendor persona: no login, only the form its link opens (D79).
    vendor_client = client_factory()
    assert vendor_client.get(reverse("vendor_onboarding_start", args=[token])).status_code == 302
    form = vendor_client.get(reverse("vendor_onboarding_form")).content.decode()
    assert "Last 4 digits" in form and "Legal name" in form
    assert _signin_redirect(
        vendor_client.get(reverse("vendor_onboarding_vendor", args=[vendor.pk]))
    )
    assert title not in [i.title for i in items_for(world.user(who))]


def _paid_vendor(world, cents=250_000):
    from operations.models import InvoicePayment, Vendor, VendorProfile

    year = timezone.localdate().year - 1
    with _sys():
        vendor = Vendor.objects.create(
            name="Mowing Crew (fictional)",
            active=True,
            address="1 Demo Lane\nNowhere, PA 19000",
            w9_on_file=True,
        )
        VendorProfile.objects.create(
            vendor=vendor,
            status="active",
            vendor_type="landscaping",
            entity_type="smllc",
            legal_name="Mowing Crew LLC (fictional)",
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


@pytest.mark.scenario("vendors.1099_list")
@pytest.mark.parametrize(
    "who", [*BOARD, "auditor", "manager", "sysadmin", "sole_owner", "tenant", "arc_reviewer"]
)
def test_the_1099_list_is_the_boards_and_the_auditors_to_read(world, as_, effects, who):
    from ledger.books import tax

    vendor, year = _paid_vendor(world)
    assert [r["vendor"].name for r in tax.vendor_1099s(year)] == [vendor.name]
    client = as_(who)
    page = client.get(reverse("tax_worksheet") + f"?year={year}")
    csv = client.get(reverse("tax_download") + f"?year={year}&format=1099_csv")
    if who in (*BOARD, "auditor"):
        assert page.status_code == 200 and "checklist-1099" in page.content.decode()
        assert csv.status_code == 200 and csv["Content-Type"].startswith("text/csv")
        body = b"".join(csv.streaming_content) if csv.streaming else csv.content
        rows = list(_csv.reader(io.StringIO(body.decode())))
        row = dict(zip(rows[0], rows[1], strict=True))
        assert row["Recipient Name"] == "Mowing Crew LLC (fictional)"
        assert row["1099-NEC Box 1 Nonemployee Compensation"] == "2500.00"
        # The board gets the last four digits to match the W-9; the auditor not even those.
        last4 = row["TIN Last 4 (match to the W-9)"]
        assert last4 == ("" if who == "auditor" else "0003"), last4
        (event,) = effects.audit("tax.exported")
        assert event.metadata["format"] == "1099_csv" and "Mowing" not in str(event.metadata)
    else:
        assert page.status_code in (403, 404) and csv.status_code in (403, 404)


# --- Community vendor reviews (vendor_reviews.yaml) ----------------------------------------


REVIEW = {
    "rating": 5,
    "work_kind": "Replaced a water heater",
    "cost_band": "500_2000",
    "text": "They came on time, explained everything and cleaned up afterwards.",
    "hire_again": True,
}


@pytest.fixture
def reviews_on(world):
    from community import vendor_reviews as svc
    from core.models import FeatureSetting

    with _sys():
        FeatureSetting.objects.update_or_create(key="vendor_reviews", defaults={"enabled": True})
    svc.ensure_default_trades()


def _submit_review(world, key, vendor=None, **over):
    from community import vendor_reviews as svc
    from community.models import VendorTrade

    user = world.user(key)
    with _sys():
        plumbing = VendorTrade.objects.get(name="Plumbing")
    return svc.submit_review(
        actor=user,
        vendor=vendor,
        new_vendor=None if vendor else {"name": "Persona Plumbing (fictional)", "trade": plumbing},
        lot=svc.writer_lots(user)[0],
        worked_on=timezone.localdate().replace(day=1),
        **{**REVIEW, **over},
    )


WRITERS = (
    "sole_owner",
    "joint_a",
    "two_lots",
    "phone_only",
    "arrears_owner",
    "authorized",
    "tenant",
)


@pytest.mark.scenario("vendors.reviews")
@pytest.mark.parametrize("who", WRITERS)
def test_a_resident_writes_a_review_the_board_approves_and_everyone_reads_it(
    world, as_, effects, reviews_on, who
):
    from community import vendor_reviews as svc

    assert as_(who).get(reverse("vendor_review_write")).status_code == 200
    review = _submit_review(world, who)
    assert review.state == "pending"
    # Nothing shows before the board decides; the writer sees it waiting.
    assert "Persona Plumbing" not in as_("joint_b").get(reverse("vendor_reviews")).content.decode()
    assert "waiting" in as_(who).get(reverse("vendor_review_mine")).content.decode().lower()
    assert (
        "Persona Plumbing"
        in as_("manager").get(reverse("vendor_review_moderation")).content.decode()
    )
    effects.mark()
    response = as_("secretary").post(reverse("vendor_review_decide", args=[review.pk, "approve"]))
    assert response.status_code == 302
    review.refresh_from_db()
    assert review.state == "approved"
    assert any("approved" in m.subject.lower() for m in effects.emailed(who))
    for reader in ("view_only", "joint_b", "president"):
        page = as_(reader).get(reverse("vendor_review_vendor", args=[review.vendor_id]))
        assert page.status_code == 200 and "Replaced a water heater" in page.content.decode()
    assert svc.directory(world.user("view_only")).exists()


@pytest.mark.scenario("vendors.reviews")
@pytest.mark.parametrize("who", ["view_only", "former_owner", "manager", "auditor", "sysadmin"])
def test_who_may_not_write_a_review(world, as_, reviews_on, who):
    from core import policy

    assert not policy.can(world.user(who), "vendor_review.write")
    assert as_(who).get(reverse("vendor_review_write")).status_code in (403, 404)
    listing = as_(who).get(reverse("vendor_reviews")).status_code
    # View-only contacts, the manager and the auditor read; a former owner and
    # the sysadmin have no community pages.
    assert listing == (200 if who in ("view_only", "manager", "auditor") else 403), listing


@pytest.mark.scenario("vendors.reviews")
@pytest.mark.parametrize("who", SIGNED_OUT)
def test_review_pages_need_sign_in(world, as_, reviews_on, who):
    for name in ("vendor_reviews", "vendor_review_write", "vendor_review_moderation"):
        assert _signin_redirect(as_(who).get(reverse(name))), name


@pytest.mark.scenario("vendors.reviews")
@pytest.mark.parametrize("who", ["president", "director"])
def test_a_board_member_never_decides_their_own_review(world, as_, effects, reviews_on, who):
    review = _submit_review(world, who)
    page = as_(who).get(reverse("vendor_review_moderation")).content.decode()
    assert "another board member handles it" in page
    assert reverse("vendor_review_decide", args=[review.pk, "approve"]) not in page
    effects.mark()
    as_(who).post(reverse("vendor_review_decide", args=[review.pk, "approve"]))
    review.refresh_from_db()
    assert review.state == "pending"
    assert effects.audit("policy.own_matter_refused")
    as_("treasurer").post(reverse("vendor_review_decide", args=[review.pk, "approve"]))
    review.refresh_from_db()
    assert review.state == "approved"


@pytest.mark.scenario("vendors.reviews")
@pytest.mark.parametrize(
    "who", ["manager", "auditor", "arc_reviewer", "joint_b", "tenant", "view_only", "sysadmin"]
)
def test_only_a_board_member_decides_a_review(world, as_, reviews_on, who):
    review = _submit_review(world, "sole_owner")
    response = as_(who).post(reverse("vendor_review_decide", args=[review.pk, "approve"]))
    assert response.status_code in (403, 404)
    review.refresh_from_db()
    assert review.state == "pending"


@pytest.mark.scenario("vendors.reviews")
@pytest.mark.parametrize("who", ["treasurer"])
def test_a_decline_needs_a_reason_the_writer_is_told(world, as_, effects, reviews_on, who):
    from community import vendor_reviews as svc

    review = _submit_review(world, "joint_a")
    with pytest.raises(svc.ReviewError):
        svc.decide(actor=world.user(who), review=review, approve=False, reason="")
    effects.mark()
    svc.decide(actor=world.user(who), review=review, approve=False, reason="Names a neighbor")
    assert any("declined" in m.subject.lower() for m in effects.emailed("joint_a"))
    assert "Names a neighbor" in as_("joint_a").get(reverse("vendor_review_mine")).content.decode()
    with pytest.raises(svc.ReviewError):
        svc.decide(actor=world.user("president"), review=review, approve=True)


@pytest.mark.scenario("vendors.reviews")
@pytest.mark.parametrize("who", ["joint_b", "tenant", "president", "two_lots"])
def test_only_the_writer_edits_or_withdraws_their_review(world, as_, reviews_on, who):
    from community import vendor_reviews as svc

    review = _submit_review(world, "joint_a")
    svc.decide(actor=world.user("secretary"), review=review, approve=True)
    client = as_(who)
    assert client.get(reverse("vendor_review_edit", args=[review.pk])).status_code in (403, 404)
    assert (
        client.post(reverse("vendor_review_action", args=[review.pk, "withdraw"])).status_code
        == 404
    )
    review.refresh_from_db()
    assert review.state == "approved"
    as_("joint_a").post(reverse("vendor_review_action", args=[review.pk, "withdraw"]))
    review.refresh_from_db()
    assert review.state == "withdrawn"


# --- Background runs (background_work.yaml) ------------------------------------------------


@pytest.mark.scenario("ops.background_runs")
@pytest.mark.parametrize("who", ["treasurer", "auditor"])
def test_a_press_is_one_run_on_the_worker_with_a_panel_only_allowed_people_read(
    world, as_, effects, who
):
    from core import background
    from core.models import BackgroundRun

    year = timezone.localdate().year
    with mock.patch("core.background._defer") as defer:
        for _ in range(2):  # a double press or a reload finds the same run
            response = as_(who).post(
                reverse("year_end_package"), {"year": str(year), "run_key": "persona-1"}
            )
            assert response.status_code == 302
        effects.flush()
    with _sys():
        (run,) = BackgroundRun.objects.filter(kind="ledger.year_end_package")
    assert run.requested_by_id == world.user(who).pk and run.state == "queued"
    defer.assert_called_once_with(run.pk)  # queued for the worker, never built in the page
    url = reverse("background_status", args=[run.pk])
    for key in (who, "president", "secretary", "auditor"):
        page = as_(key).get(url)
        assert page.status_code == 200 and page["Cache-Control"] == "no-store", key
    for key in ("manager", "sysadmin", "sole_owner", "tenant", "arc_reviewer", "former_owner"):
        assert as_(key).get(url).status_code == 404, key  # out of scope is 404
    for key in SIGNED_OUT:
        assert _signin_redirect(as_(key).get(url))
    # The worker builds it as the person who pressed, and the panel says so.
    state = background.execute(run.pk)
    run.refresh_from_db()
    if state == "done":
        assert run.message.startswith("Package built:") and run.result_url
    else:
        assert state == "failed" and run.error and "Traceback" not in run.error
    body = as_(who).get(url).content.decode()
    assert "data-poll" not in body  # a finished panel stops polling


@pytest.mark.scenario("ops.background_runs")
@pytest.mark.parametrize("who", ["manager", "sole_owner", "sysadmin", "tenant"])
def test_who_may_not_build_the_package_cannot_start_the_run(world, as_, who):
    from core.models import BackgroundRun

    year = timezone.localdate().year
    with mock.patch("core.background._defer"):
        response = as_(who).post(reverse("year_end_package"), {"year": str(year), "run_key": "x"})
    assert response.status_code in (403, 404)
    with _sys():
        assert not BackgroundRun.objects.filter(kind="ledger.year_end_package").exists()


# --- Server tasks: Restart the portal, Restore from a backup (ops_043.yaml, ops_045.yaml) --


@pytest.mark.scenario("ops.server_tasks")
@pytest.mark.parametrize("who", ["sysadmin"])
def test_the_sysadmin_restarts_the_portal_once_confirmed(world, as_, effects, who):
    from core import host_tasks
    from core.models import HostTask, UpdateStatus

    with _sys():
        UpdateStatus.objects.update_or_create(pk=1, defaults={"agent_seen_at": timezone.now()})
    url = reverse("system_restart")
    page = as_(who).get(url).content.decode()
    assert "<h1>Restart the portal</h1>" in page
    effects.mark()
    response = as_(who).post(url, {"confirm": host_tasks.RESTART_CONFIRM_VALUE})
    assert response.status_code == 302
    with _sys():
        task = HostTask.objects.get(kind="restart_app")
    assert (task.state, task.requested_by_id) == ("requested", world.user(who).pk)
    (event,) = effects.audit("system.task_requested")
    assert event.metadata == {"kind": "restart_app"}
    # At most once every 10 minutes.
    with _sys():
        HostTask.objects.filter(pk=task.pk).update(state="succeeded", finished_at=timezone.now())
    again = as_(who).post(url, {"confirm": host_tasks.RESTART_CONFIRM_VALUE}, follow=True)
    assert "Another restart can be asked for in 10 minutes." in again.content.decode()


OFF_SYSADMIN = (
    *BOARD,
    "manager",
    "auditor",
    "arc_reviewer",
    "sole_owner",
    "tenant",
    "former_owner",
)


@pytest.mark.scenario("ops.server_tasks")
@pytest.mark.parametrize("who", OFF_SYSADMIN)
def test_only_the_sysadmin_restarts_or_restores(world, as_, effects, who):
    from core import host_tasks
    from core.models import HostTask

    client = as_(who)
    for name in ("system_restart", "backup_restore"):
        assert client.get(reverse(name)).status_code == 403, name
    assert (
        client.post(
            reverse("system_restart"), {"confirm": host_tasks.RESTART_CONFIRM_VALUE}
        ).status_code
        == 403
    )
    assert (
        client.post(
            reverse("backup_restore"), {"backup": "local:2026-11-20T0230Z", "confirm": "RESTORE"}
        ).status_code
        == 403
    )
    with _sys():
        assert not HostTask.objects.exists()
    assert not effects.audit("system.task_requested")


@pytest.mark.scenario("ops.server_tasks")
@pytest.mark.parametrize("who", SIGNED_OUT)
def test_server_task_pages_need_sign_in(world, as_, who):
    for name in ("system_restart", "backup_restore", "system_status", "incidents"):
        assert _signin_redirect(as_(who).get(reverse(name))), name


def _backup_points():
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
                            "stamp": "2026-11-20T0230Z",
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


@pytest.mark.scenario("ops.server_tasks")
@pytest.mark.parametrize("who", ["sysadmin"])
def test_the_sysadmin_restores_a_listed_backup_and_the_board_is_told(world, as_, effects, who):
    from core.models import HostTask

    _backup_points()
    url = reverse("backup_restore")
    page = as_(who).get(url)
    # Just signed in with the authenticator app: a fresh second factor.
    assert page.status_code == 200, page.get("Location")
    effects.mark()
    # A path, an unlisted point or the wrong word is refused.
    for bad in (
        {"backup": "local:../../etc", "confirm": "RESTORE"},
        {"backup": "local:2026-11-20T0230Z", "confirm": "restore"},
    ):
        as_(who).post(url, bad)
    with _sys():
        assert not HostTask.objects.exists()
    response = as_(who).post(url, {"backup": "local:2026-11-20T0230Z", "confirm": "RESTORE"})
    assert response.status_code == 302
    with _sys():
        task = HostTask.objects.get()
    assert (task.kind, task.backup) == ("restore_backup", "local:2026-11-20T0230Z")
    (event,) = effects.audit("system.task_requested")
    assert event.metadata == {"kind": "restore_backup", "backup": "local:2026-11-20T0230Z"}
    for key in (*BOARD, "sysadmin"):
        mails = effects.emailed(key)
        assert mails and all("restore" in m.subject.lower() for m in mails), key
    for key in ("manager", "auditor", "sole_owner"):
        assert not effects.emailed(key), key
    # The board sees it in the server task history; owners never.
    assert "Restore from a backup" in as_("treasurer").get(reverse("server_tasks")).content.decode()
    assert as_("sole_owner").get(reverse("server_tasks")).status_code == 403


@pytest.mark.scenario("ops.server_tasks")
@pytest.mark.parametrize("who", ["sysadmin"])
def test_a_finished_task_emails_its_result_once(world, effects, who):
    from core import host_tasks
    from core.models import HostTask

    start = timezone.now() - datetime.timedelta(seconds=95)
    with _sys():
        HostTask.objects.create(
            kind="restore_backup",
            requested_by=world.user(who),
            state="succeeded",
            started_at=start,
            finished_at=start + datetime.timedelta(seconds=95),
            summary="Restored the backup of 2026-11-20T0230Z",
            output_tail="owner someone@example.com\nHOA_OWNER_DB_PASSWORD=[hidden]",
        )
    effects.mark()
    host_tasks.record_finished()
    (mine,) = effects.emailed(who)
    assert "succeeded" in mine.subject and "Took: 1 min 35 s" in mine.body
    assert "someone@example.com" not in mine.body and "PASSWORD" not in mine.body
    assert effects.emailed("president")  # a restore also tells the board
    assert not effects.emailed("sole_owner")
    effects.mark()
    host_tasks.record_finished()
    assert not effects.emails  # once


# --- Incidents, provider tests, the unified history (ops_050.yaml) -------------------------


@pytest.mark.scenario("ops.incidents")
@pytest.mark.parametrize("who", ["sysadmin", "president", "director"])
def test_an_incident_is_declared_worked_and_closed_by_the_board_or_sysadmin(
    world, as_, effects, who
):
    from core import incidents
    from core.models import Incident

    effects.mark()
    response = as_(who).post(
        reverse("incidents"),
        {
            "title": "Outgoing email down (persona)",
            "kind": "operational",
            "severity": "sev3",
            "summary": "Provider tests show the relay refusing the key.",
        },
    )
    assert response.status_code == 302
    with _sys():
        incident = Incident.objects.get(title="Outgoing email down (persona)")
    told = {m.to[0] for m in effects.emails}
    assert {world[k].email for k in (*BOARD, "sysadmin")} <= told
    assert world["sole_owner"].email not in told and world["manager"].email not in told
    assert all("relay" not in m.body for m in effects.emails)  # never the typed words
    url = reverse("incident_detail", args=[incident.pk])
    assert (
        as_("treasurer").post(url, {"step": "entry", "kind": "action", "text": "Key replaced."})
    ).status_code == 302
    # The auditor reads it and adds nothing.
    auditor = as_("auditor").get(url).content.decode()
    assert "Outgoing email down (persona)" in auditor and "Add to the timeline" not in auditor
    assert (
        as_("auditor").post(url, {"step": "entry", "kind": "note", "text": "x"}).status_code == 403
    )
    incidents.close(
        incident,
        breach_assessment="none",
        cause="Key revoked at the provider.",
        review="Found within the hour.",
        actor=world.user(who),
    )
    assert not incidents.is_open(incident)
    actions = {e.action for e in effects.audit() if e.action.startswith("incident.")}
    assert {"incident.declared", "incident.entry_added", "incident.closed"} <= actions
    for e in effects.audit():
        if e.action.startswith("incident."):
            assert "relay" not in str(e.metadata) and "Key replaced" not in str(e.metadata)


@pytest.mark.scenario("ops.incidents")
@pytest.mark.parametrize(
    "who", ["manager", "arc_reviewer", "sole_owner", "tenant", "view_only", "former_owner"]
)
def test_nobody_else_reads_or_declares_an_incident(world, as_, who):
    from core import incidents
    from core.models import Incident

    incident = incidents.declare(
        title="Backups failing (persona)",
        kind="operational",
        severity="sev2",
        summary="36 hours.",
        actor=world.user("sysadmin"),
    )
    client = as_(who)
    assert client.get(reverse("incidents")).status_code == 403
    assert client.get(reverse("incident_detail", args=[incident.pk])).status_code == 403
    client.post(reverse("incidents"), {"title": "X", "kind": "operational", "severity": "sev3"})
    with _sys():
        assert Incident.objects.count() == 1


@pytest.mark.scenario("ops.incidents")
@pytest.mark.parametrize("who", ["sysadmin", *BOARD, "manager", "auditor", "sole_owner"])
def test_provider_test_history_is_the_sysadmins(world, as_, who):
    status = as_(who).get(reverse("provider_checks")).status_code
    assert status == (200 if who == "sysadmin" else 403)


@pytest.mark.scenario("ops.subject_history")
@pytest.mark.parametrize(
    "who", ["sole_owner", "joint_a", "joint_b", "two_lots", "authorized", "tenant", "buyer"]
)
def test_a_resident_sees_only_their_own_homes_history(world, as_, who):
    from operations import services

    req = services.submit_request(
        lot=world["sole_owner"].lot,
        request_type="maintenance",
        subject="Gutter leaks (persona)",
        description="Back corner.",
        actor=world.user("sole_owner"),
    )
    own = world[who].lot
    page = as_(who).get(reverse("timeline_lot", args=[own.pk]))
    other = world.lots["arrears_owner"]
    assert as_(who).get(reverse("timeline_lot", args=[other.pk])).status_code == 404
    request_page = as_(who).get(reverse("timeline_request", args=[req.pk]))
    if who == "tenant":
        # A tenant has the community pages and their own requests, not the account's history.
        assert page.status_code in (403, 404)
    else:
        assert page.status_code == 200
    if who == "sole_owner":
        assert request_page.status_code == 200
        assert "Gutter leaks (persona)" in request_page.content.decode()
    else:
        assert request_page.status_code in (403, 404), who


@pytest.mark.scenario("ops.subject_history")
@pytest.mark.parametrize("who", [*BOARD, "manager", "auditor", "sole_owner", "tenant", "sysadmin"])
def test_a_vendors_history_is_a_staff_page(world, as_, who):
    from operations import services

    vendor = services.save_vendor(name="History Vendor (fictional)", actor=world.user("manager"))
    status = as_(who).get(reverse("timeline_vendor", args=[vendor.pk])).status_code
    if who in (*BOARD, "manager", "auditor"):
        assert status == 200, who
    else:
        assert status in (403, 404), who


@pytest.mark.scenario("ops.subject_history")
@pytest.mark.parametrize("who", ["president", "treasurer"])
def test_a_board_members_own_home_reads_as_the_homeowners(world, who):
    from core import subject_timeline

    own = subject_timeline.for_subject("lot", world[who].lot.pk, world.user(who))
    assert not own.staff  # no audit trail, no internal notes on one's own home
    other = subject_timeline.for_subject("lot", world["sole_owner"].lot.pk, world.user(who))
    assert other.staff


# --- Dashboards: one per mode, the plain hub, Homeowner home (dashboards_069.yaml,
# dashboard_hub_057.yaml, dashboard_plain.yaml, dashboard_digest_effort_049.yaml,
# owner_home_todos_0642.yaml) -------------------------------------------------------------


def _dashboard(client, mode=None) -> str:
    if mode:
        client.post(reverse("ui_mode"), {"mode": mode, "next": "/"})
    response = client.get(reverse("home"))
    assert response.status_code == 200
    return response.content.decode()


def _other_addresses(world, who) -> list[str]:
    mine = {lot.pk for lot in world[who].lots}
    return [lot.street_address for lot in world.lots.values() if lot.pk not in mine]


@pytest.mark.scenario("dashboards.modes")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_sees_one_mode_at_a_time_and_the_switch_grants_nothing(world, as_, who):
    client = as_(who)
    board = _dashboard(client, "board")
    assert 'id="zone-board"' in board and 'id="zone-home"' not in board
    assert 'data-testid="plain-tiles"' in board and 'data-testid="owner-balance"' not in board
    assert 'data-testid="money-glance"' in board  # the board may see finance
    home = _dashboard(client, "home")
    assert 'id="zone-home"' in home and 'id="zone-board"' not in home
    balance = home.split('data-testid="owner-balance"', 1)[1].split("</section>", 1)[0]
    assert world[who].lot.street_address in home
    for address in _other_addresses(world, who):
        assert address not in balance, address
    # Homeowner Mode is presentation only: the board pages still open (D116).
    assert client.get(reverse("people")).status_code == 200
    assert client.get(reverse("board_activity")).status_code == 200


HOME_ONLY = (
    "sole_owner",
    "joint_a",
    "mixed_joint",
    "two_lots",
    "phone_only",
    "paper_owner",
    "autopay_owner",
    "credit_owner",
    "arrears_owner",
    "buyer",
    "authorized",
    "view_only",
)


@pytest.mark.scenario("dashboards.homeowner_home")
@pytest.mark.parametrize("who", HOME_ONLY)
def test_a_homeowner_sees_only_their_own_home_and_balance(world, as_, who):
    html = _dashboard(as_(who))
    assert 'id="zone-board"' not in html and 'data-testid="plain-tiles"' not in html
    assert 'data-testid="money-glance"' not in html
    assert 'data-testid="owner-balance"' in html
    for lot in world[who].lots:
        assert lot.street_address in html, lot.street_address
    for address in _other_addresses(world, who):
        assert address not in html, address
    pay = 'data-testid="owner-pay-now"' in html or 'data-testid="pay-now"' in html
    if who == "view_only":
        assert not pay  # a view-only contact never gets Pay now
    if who == "arrears_owner":
        owed = f"{(3 * P.MONTHLY_CENTS + 2_500) / 100:,.2f}"
        assert owed in html
        todo = html.split('data-testid="what-you-need"', 1)[1].split("</section>", 1)[0]
        assert 'data-testid="pay-now"' in todo or "Pay" in todo
    # The board's activity feed is never an owner's page.
    assert as_(who).get(reverse("board_activity")).status_code == 404


@pytest.mark.scenario("dashboards.homeowner_home")
@pytest.mark.parametrize("who", ["sole_owner", "two_lots", "arrears_owner"])
def test_for_you_to_do_never_shows_another_homes_steps(world, as_, who):
    from operations import services

    services.submit_request(
        lot=world["joint_a"].lot,
        request_type="maintenance",
        subject="Joint home only (persona)",
        description="x",
        actor=world.user("joint_a"),
    )
    html = _dashboard(as_(who))
    assert "Joint home only (persona)" not in html
    joint = _dashboard(as_("joint_b"))
    assert world["joint_a"].lot.street_address in joint


@pytest.mark.scenario("dashboards.homeowner_home")
@pytest.mark.parametrize("who", ["tenant", "former_owner"])
def test_a_tenant_and_a_former_owner_get_no_pay_now_and_no_board_parts(world, as_, who):
    html = _dashboard(as_(who))
    assert 'id="zone-board"' not in html and 'data-testid="money-glance"' not in html
    assert 'data-testid="owner-pay-now"' not in html
    for address in _other_addresses(world, who):
        assert address not in html, address


@pytest.mark.scenario("dashboards.staff_start")
@pytest.mark.parametrize("who", ["auditor", "manager", "sysadmin"])
def test_staff_start_pages_follow_the_role(world, as_, who):
    html = _dashboard(as_(who))
    for address in _other_addresses(world, who):
        assert address not in html, address  # no home of their own, no owner's home
    if who == "auditor":
        card = html.split('data-testid="auditor-start"', 1)[1].split("</section>", 1)[0]
        assert "Read-only" in card
        for name in ("audit_exports", "reports", "general_ledger"):
            assert f'href="{reverse(name)}"' in card
        for gone in ("next-steps", "waiting-on-others", "plain-tiles"):
            assert gone not in html
    else:
        assert 'data-testid="auditor-start"' not in html
    if who == "manager":
        assert 'data-testid="money-glance"' in html
    if who == "sysadmin":
        assert 'data-testid="money-glance"' not in html


@pytest.mark.scenario("dashboards.staff_start")
@pytest.mark.parametrize("who", [*BOARD, "manager", "auditor", "arc_reviewer", "sysadmin"])
def test_what_happened_follows_each_role(world, as_, who):
    from core import activity

    response = as_(who).get(reverse("board_activity") + "?range=all")
    if who == "sysadmin":
        assert response.status_code == 404
        return
    assert response.status_code == 200 and "<h1>What happened</h1>" in response.content.decode()
    kinds = {r.kind for r in activity.feed(world.user(who))}
    if who == "arc_reviewer":
        assert not kinds & {"money", "requests", "people"}
    if who in BOARD:
        # Payments only as daily totals, never per home.
        for row in activity.feed(world.user(who)):
            if row.kind == "money" and "payment" in row.text.lower():
                assert "Persona Lane" not in row.text


@pytest.mark.scenario("dashboards.board_digest")
@pytest.mark.parametrize("who", ["president", "secretary"])
def test_a_board_member_chooses_a_weekly_digest_and_board_mail_is_collected(
    world, as_, effects, who
):
    from comms import board_digest
    from comms.models import BoardDigestItem
    from comms.notify import mail_board, send_now

    page = as_(who).get(reverse("my_profile")).content.decode()
    assert "Daily digest" in page and "Weekly digest" in page
    as_(who).post(
        reverse("my_profile"),
        {"section": "prefs", "weekly_digest": "now", "board_email_mode": "weekly"},
    )
    effects.mark()
    email = world[who].email
    mail_board([email], subject="Renewals coming up (persona)", body="Open the renewals.")
    mail_board([email], subject="Vendor papers (persona)", body="x", area="Vendors")
    assert not effects.emailed(who)  # held for the digest
    with _sys():
        assert BoardDigestItem.objects.filter(user=world.user(who)).count() == 2
    # Mail to an owner about their own home is never held.
    send_now([email], subject="Your statement (persona)", body="x")
    assert [m.subject for m in effects.emailed(who)] == ["Your statement (persona)"]
    effects.mark()
    assert board_digest.send_digests("weekly") >= 1
    (digest,) = effects.emailed(who)
    assert "board digest" in digest.subject and "2 board updates in 2 areas" in digest.body
    assert "Vendors (1)" in digest.body and "unsubscribe" not in digest.body.lower()
    # Others on Immediately are not in a digest.
    assert not effects.emailed("treasurer")


@pytest.mark.scenario("dashboards.board_digest")
@pytest.mark.parametrize(
    "who", ["sole_owner", "tenant", "view_only", "former_owner", "manager", "auditor"]
)
def test_only_board_and_staff_choose_a_digest(world, as_, who):
    """The choice is for people with board or staff mail (has_board_work):
    the board, the manager, the auditor, ARC reviewers and the sysadmin."""
    from community.models import ContactProfile

    client = as_(who)
    staff = who in ("manager", "auditor")
    assert ("Board emails" in client.get(reverse("my_profile")).content.decode()) is staff
    client.post(
        reverse("my_profile"),
        {"section": "prefs", "weekly_digest": "now", "board_email_mode": "daily"},
    )
    with _sys():
        profile = ContactProfile.objects.filter(person=world[who].person).first()
    mode = profile.board_email_mode if profile else "now"
    assert mode == ("daily" if staff else "now"), mode


# --- Owner help (owner_help.yaml) ----------------------------------------------------------


@pytest.mark.scenario("help.owner_help")
@pytest.mark.parametrize(
    "who",
    [
        "sole_owner",
        "joint_a",
        "two_lots",
        "phone_only",
        "authorized",
        "view_only",
        "tenant",
        "president",
        "manager",
        "auditor",
        "sysadmin",
    ],
)
def test_getting_started_steps_follow_the_role(world, as_, who):
    from community import checklist

    keys = [s.key for s in checklist.steps(world.user(who))]
    page = as_(who).get(reverse("getting_started"))
    if who in ("manager", "auditor"):
        assert keys == [] and page.status_code == 403  # staff without a home
        return
    if who == "sysadmin":
        # The sysadmin's own first steps (sign-in, then the server's set-up), no owner steps.
        assert "sys_tasks" in keys and not {"notices", "statements"} & set(keys), keys
        return
    assert page.status_code == 200
    if who in ("authorized", "view_only"):
        assert "statements" in keys and "notices" not in keys
    elif who == "tenant":
        assert "statements" not in keys and "notices" not in keys
        assert {"signin", "contact", "documents", "board", "ask"} <= set(keys)
    else:
        assert keys[:3] == ["signin", "contact", "notices"], keys
        assert {"statements", "documents", "board", "ask"} <= set(keys)


@pytest.mark.scenario("help.owner_help")
@pytest.mark.parametrize("who", ["treasurer", "director"])
def test_the_board_writes_its_own_words_on_a_help_page(world, as_, effects, who):
    from community.models import HelpText

    body = "<script>alert(1)</script> Pay by the **first** of the month."
    response = as_(who).post(reverse("help_text_save", args=["paying"]), {"body": body})
    assert response.status_code == 302
    (event,) = effects.audit("help.text_saved")
    assert event.metadata["topic"] == "paying" and "first" not in str(event.metadata)
    for reader in ("sole_owner", "authorized", "view_only"):
        page = as_(reader).get(reverse("help_topic", args=["paying"])).content.decode()
        assert "<strong>first</strong>" in page and "<script>alert(1)" not in page, reader
    with _sys(), pytest.raises(Exception):  # noqa: B017 - AppendOnlyError
        HelpText.objects.filter(topic="paying").update(body="changed")


@pytest.mark.scenario("help.owner_help")
@pytest.mark.parametrize(
    "who", ["manager", "auditor", "sole_owner", "authorized", "tenant", "arc_reviewer"]
)
def test_only_the_board_edits_help_text(world, as_, who):
    from community.models import HelpText

    response = as_(who).post(reverse("help_text_save", args=["paying"]), {"body": "Mine"})
    assert response.status_code in (403, 404)
    with _sys():
        assert not HelpText.objects.exists()


@pytest.mark.scenario("help.owner_help")
@pytest.mark.parametrize(
    "who", ["sole_owner", "joint_b", "authorized", "tenant", "president", "view_only", "manager"]
)
def test_ask_the_board_from_help(world, as_, who):
    response = as_(who).get(reverse("ask_board"))
    if who in ("view_only", "manager"):
        page = response.content.decode()
        assert response.status_code == 200 and "<h1>Ask the board</h1>" in page
        if who == "view_only":
            assert "authorized contacts can ask" in page
        return
    assert response.status_code == 302
    assert response["Location"] == reverse("requests") + "?mine=1&new=1#new-request"
    assert 'id="new-request" open' in as_(who).get(response["Location"]).content.decode()


@pytest.mark.scenario("help.owner_help")
@pytest.mark.parametrize("who", SIGNED_OUT)
def test_no_help_page_opens_signed_out(world, as_, who):
    for name, args in (
        ("help", []),
        ("welcome", []),
        ("getting_started", []),
        ("ask_board", []),
        ("help_topic", ["paying"]),
    ):
        assert _signin_redirect(as_(who).get(reverse(name, args=args))), name


# --- My profile: the whole home address (ops_0650.yaml) ------------------------------------


TOWN = "Exampletown, PA 00000"  # fictional


def _mailing(client) -> str:
    import html

    page = html.unescape(client.get(reverse("my_profile")).content.decode())
    section = page[page.index('id="mailing"') :]
    return section[: section.index('id="choices"')]


@pytest.mark.scenario("people.profile_home_address")
@pytest.mark.parametrize(
    "who", ["sole_owner", "joint_a", "two_lots", "president", "manager", "tenant"]
)
def test_my_profile_offers_only_the_persons_own_home_with_the_town_line(world, as_, who):
    from community.models import CommunityProfile

    CommunityProfile.get()
    with _sys():
        CommunityProfile.objects.filter(pk=1).update(home_town_line=TOWN)
    section = _mailing(as_(who))
    owned = world[who].lots if who not in ("tenant", "manager") else []
    offered = [lot for lot in owned if f"({lot.street_address}, {TOWN})" in section]
    # One home is offered: a two-home owner gets their first home (the choice
    # is "Same as my home's address", one address).
    assert len(offered) == (1 if owned else 0), [lot.street_address for lot in owned]
    owned_addresses = {lot.street_address for lot in owned}
    for address in _other_addresses(world, who):
        assert address not in section or address in owned_addresses, address
    if not owned:
        assert TOWN not in section
