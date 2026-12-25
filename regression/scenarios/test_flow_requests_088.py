"""End-to-end hand-offs for what owners ask for (owner 2026-12-08, 0.88.0):
an owner question, a resale certificate and a records request, each walked
through the pages from the owner's ask to the answer reaching the owner, with
a manager serving and with none. After every step: the actor's page shows the
new state, whoever acts next has it waiting in My items and opens it, nobody
else has it (``flows.handed_to``)."""

from __future__ import annotations

import pytest
from django.urls import reverse

from regression.scenarios import flows as F

pytestmark = pytest.mark.django_db

MANAGER = pytest.mark.parametrize("manager", [True, False], ids=["manager", "no_manager"])


def _sys():
    from core.scoping import system_access

    return system_access("flow: requests")


# --- Owner question: ask -> board reply -> owner reply -> resolve -> reopen --------------


@pytest.mark.scenario("flow.owner_request", persona="sole_owner")
@MANAGER
def test_flow_an_owner_question_from_ask_to_reopen(world, as_, effects, manager):
    from operations.models import OwnerRequest

    F.setup(world, manager)
    staff = F.staff(manager)
    answerer = F.first_staff(manager)
    owner = world["sole_owner"]

    # 1. The owner asks on My requests.
    effects.mark()
    response = as_("sole_owner").post(
        reverse("requests") + "?mine=1",
        {
            "lot": str(owner.lot.pk),
            "request_type": "maintenance",
            "subject": "Gate latch broken (flow)",
            "description": "The pool gate does not latch.",
        },
    )
    assert response.status_code == 302
    with _sys():
        req = OwnerRequest.objects.get(subject="Gate latch broken (flow)")
    url = reverse("request_detail", args=[req.pk])
    assert response["Location"] == url
    assert "Gate latch broken (flow)" in F.page(as_, "sole_owner", url)
    F.handed_to(world, as_, url, staff, step="the owner asks")

    # 2. The manager (or, with none, a board member) replies in the thread.
    effects.mark()
    as_(answerer).post(
        reverse("thread_post", args=["request", req.pk]), {"body": "A locksmith comes Friday."}
    )
    req.refresh_from_db()
    assert req.state == "in_progress"
    F.emailed(effects, ["sole_owner"])
    assert "A locksmith comes Friday." in F.page(as_, "sole_owner", url)
    F.handed_to(world, as_, url, staff, step="the first reply")

    # 3. The owner answers back; the staff side is told.
    effects.mark()
    as_("sole_owner").post(
        reverse("thread_post", args=["request", req.pk]), {"body": "Thank you, Friday works."}
    )
    assert effects.emails, "nobody on the staff side was told of the owner's reply"
    assert "Thank you, Friday works." in F.page(as_, answerer, url)

    # 4. Resolved: the owner is emailed and it leaves the staff's My items.
    effects.mark()
    assert (
        as_(answerer).post(reverse("request_action", args=[req.pk, "resolve"])).status_code == 302
    )
    req.refresh_from_db()
    assert req.state == "resolved"
    F.emailed(effects, ["sole_owner"], "resolved")
    assert "reopen" in F.page(as_, "sole_owner", url).lower()
    F.handed_to(world, as_, url, set(), step="resolved")

    # 5. The owner reopens it with a note: back with the staff.
    effects.mark()
    response = as_("sole_owner").post(
        reverse("request_action", args=[req.pk, "reopen"]), {"note": "It came loose again."}
    )
    assert response.status_code == 302
    req.refresh_from_db()
    assert req.state == "in_progress"
    F.handed_to(world, as_, url, staff, step="reopened")


# --- Resale certificate: request -> prepare -> issue -> the owner downloads it -------------


@pytest.mark.scenario("flow.resale", persona="sole_owner")
@MANAGER
def test_flow_a_resale_certificate_from_request_to_the_owners_download(
    world, as_, effects, manager
):
    from ledger.models import ResaleRequest

    F.setup(world, manager)
    staff = F.staff(manager)
    preparer = F.first_staff(manager)
    owner = world["sole_owner"]

    # 1. The owner asks for a certificate for their home.
    effects.mark()
    response = as_("sole_owner").post(
        reverse("resales"),
        {
            "lot": owner.lot.pk,
            "requester_name": "Sam Seller (flow)",
            "requester_email": "agent.flow@persona.example.com",
        },
    )
    assert response.status_code == 302
    with _sys():
        req = ResaleRequest.objects.get(requester_name="Sam Seller (flow)")
    url = reverse("resale_detail", args=[req.pk])
    F.handed_to(world, as_, url, staff, step="the owner asks")
    F.emailed(effects, sorted(staff), "Resale certificate requested")
    assert not effects.emailed("sole_owner")

    # 2. Start preparing: still with the staff, the next step named.
    as_(preparer).post(reverse("resale_action", args=[req.pk, "start"]))
    req.refresh_from_db()
    assert req.state == "in_progress"
    F.handed_to(world, as_, url, staff, step="started")

    # D-NEEDS: what Issue still needs links to where it is set; the certificate's own
    # answers are this page's fields, for whoever prepares it.
    page = as_(preparer).get(url).content.decode()
    if 'data-testid="resale-issue-needs"' in page:
        assert 'class="need-link"' in page
        assert 'href="#cert-' in page or 'data-testid="resale-answers"' in page

    # 3. Issued: off everyone's list; the owner and the update address are told.
    # 0.89.0 (D192): the § 5407(a) answers, a policy and the documents first.
    from ledger import demo_resale

    demo_resale.ready(world.user("treasurer"), req, preparer=world.user(preparer))
    effects.mark()
    as_(preparer).post(reverse("resale_action", args=[req.pk, "issue"]))
    req.refresh_from_db()
    assert req.state == "issued"
    F.handed_to(world, as_, url, set(), step="issued")
    F.emailed(effects, ["sole_owner"], "issued")
    assert effects.emailed("agent.flow@persona.example.com")
    pdf = as_("sole_owner").get(reverse("resale_pdf", args=[req.pk]))
    assert pdf.status_code == 200 and pdf["Content-Type"] == "application/pdf"
    # Another owner never reaches it.
    assert as_("joint_a").get(url).status_code == 404


# --- Payoff page by itself: the owner asks -> issued -> the closing's check recorded --------


@pytest.mark.scenario("flow.payoff", persona="sole_owner")
@MANAGER
def test_flow_a_payoff_page_from_request_to_the_closing_check(world, as_, effects, manager):
    from ledger.models import ResaleRequest

    F.setup(world, manager)
    staff = F.staff(manager)
    preparer = F.first_staff(manager)
    owner = world["sole_owner"]
    from ledger import demo_resale

    demo_resale.ready(world.user("treasurer"), preparer=world.user(preparer))

    # 1. The owner asks, for a refinance: it waits on the staff, with nothing to prepare.
    effects.mark()
    as_("sole_owner").post(
        reverse("resales"),
        {"lot": owner.lot.pk, "requester_name": "Lee Lender (flow)", "purpose": "payoff"},
    )
    with _sys():
        req = ResaleRequest.objects.get(requester_name="Lee Lender (flow)")
    assert req.payoff_only
    url = reverse("resale_detail", args=[req.pk])
    F.handed_to(world, as_, url, staff, step="the owner asks")
    F.emailed(effects, sorted(staff), "Payoff page requested")

    # 2. One press issues it; the owner is told and opens it.
    effects.mark()
    as_(preparer).post(reverse("resale_action", args=[req.pk, "issue"]))
    req.refresh_from_db()
    assert req.state == "issued"
    F.handed_to(world, as_, url, set(), step="issued")
    F.emailed(effects, ["sole_owner"], "Payoff page")
    pdf = as_("sole_owner").get(reverse("resale_pdf", args=[req.pk]))
    assert pdf.status_code == 200 and pdf["Content-Type"] == "application/pdf"
    assert as_("joint_a").get(url).status_code == 404

    # 3. Those who record payments get the closing check's form filled in.
    form = reverse("lot_ledger", args=[owner.lot.pk]) + f"?payoff={req.pk}"
    page = as_(preparer).get(url).content.decode()
    if 'data-testid="record-closing-check"' in page:
        assert 'data-testid="closing-payment"' in as_(preparer).get(form).content.decode()


# --- Records request: ask -> acknowledge -> share a document -> fulfil -> owner opens it -----


@pytest.mark.scenario("flow.records_request", persona="sole_owner")
@MANAGER
def test_flow_a_records_request_from_ask_to_the_shared_document(world, as_, effects, manager):
    from documents import services as docs
    from documents.tests.helpers import pdf
    from governance.models import RecordsRequest

    F.setup(world, manager)
    staff = F.staff(manager)
    clerk = F.first_staff(manager)
    budget = docs.create_document(
        title="Budget 2026 (flow)",
        category="financial",
        visibility="owners",
        file=pdf("budget.pdf"),
        actor=world.user("president"),
    )
    legal = docs.create_document(
        title="Counsel letter (flow)",
        category="financial",
        visibility="board",
        file=pdf("letter.pdf"),
        actor=world.user("president"),
    )

    # 1. The owner asks.
    effects.mark()
    as_("sole_owner").post(reverse("records_requests"), {"description": "The 2026 budget"})
    with _sys():
        req = RecordsRequest.objects.get(description="The 2026 budget")
    url = reverse("records_request_detail", args=[req.pk])
    F.handed_to(world, as_, url, staff, step="the owner asks")
    F.emailed(effects, sorted(staff), "Records request received")
    staff_page = F.page(as_, clerk, url)
    assert world["sole_owner"].person.display_name in staff_page
    assert world["sole_owner"].lot.label in staff_page

    # 2. Acknowledged: the owner is told; still with the staff.
    effects.mark()
    as_(clerk).post(reverse("records_request_action", args=[req.pk, "acknowledge"]))
    req.refresh_from_db()
    assert req.state == "in_progress"
    F.emailed(effects, ["sole_owner"], "received")
    F.handed_to(world, as_, url, staff, step="acknowledged")

    # 3. A document shared; a board-only one is never offered.
    staff_page = F.page(as_, clerk, url)
    assert "Budget 2026 (flow)" in staff_page and "Counsel letter (flow)" not in staff_page
    as_(clerk).post(reverse("records_request_share", args=[req.pk]), {"document": budget.pk})
    as_(clerk).post(reverse("records_request_share", args=[req.pk]), {"document": legal.pk})
    owner_page = F.page(as_, "sole_owner", url)
    assert "Budget 2026 (flow)" in owner_page and "Counsel letter (flow)" not in owner_page

    # 4. Fulfilled: the owner is emailed the link and opens the document.
    effects.mark()
    as_(clerk).post(reverse("records_request_action", args=[req.pk, "fulfil"]))
    req.refresh_from_db()
    assert req.state == "fulfilled"
    F.handed_to(world, as_, url, set(), step="fulfilled")
    doc_url = reverse("document_detail", args=[budget.pk])
    F.emailed(effects, ["sole_owner"], doc_url)
    assert as_("sole_owner").get(doc_url).status_code == 200
    assert as_("joint_a").get(url).status_code == 404
