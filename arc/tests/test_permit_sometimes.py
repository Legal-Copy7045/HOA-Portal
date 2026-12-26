"""0.81.0 (owner 2026-12-06): a fourth township permit rule, "Sometimes needed".

Advice only ("we're not the township police"): the owner is told to check
with the township for their project, the committee sees that the owner was
told, and it never holds up a full approval. Needed and size rules (D172,
D119) are unchanged."""

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.urls import reverse
from django.utils import timezone

from arc import permits, services
from arc.models import ArcProjectType, ArcRequest, ArcState
from arc.tests import test_arc
from arc.views import ProjectForm
from audit.models import AuditEvent
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access
from core.tests.page_parts import without_waiting_strip

pytestmark = pytest.mark.django_db

w = test_arc.w

OWNER_ADVICE = (
    "A township permit is sometimes needed for Patio. "
    "Check with the township for your specific project."
)
REVIEWER_BADGE = "Permit sometimes needed (advice shown to the owner)"


@pytest.fixture
def kinds(w):
    def make(name, **fields):
        return ArcProjectType.objects.update_or_create(
            name=name, defaults={"active": True, **fields}
        )[0]

    return {
        "patio": make(
            "Patio",
            permit_rule=permits.SOMETIMES,
            permit_note="Larger patios may need a zoning permit.",
            permit_citation="Township code 4.2",
        ),
        "fence": make("Fence", permit_rule="always"),
        "shed": make(
            "Shed", permit_rule="above_size", permit_threshold=Decimal("144"), permit_unit="sq ft"
        ),
        "play": make("Play equipment", permit_rule="none"),
    }


def _req(w, types, sizes=None, state=ArcState.IN_REVIEW, lot=None, owner=None):
    req = services.create_request(
        lot=lot or w["lot"],
        title="Backyard project",
        description="Details",
        project_types=types,
        project_sizes=sizes,
        actor=owner or w["owner"],
    )
    with system_access("test"):
        ArcRequest.objects.filter(pk=req.pk).update(
            state=state, review_due_on=timezone.localdate() + timedelta(days=30)
        )
    req.refresh_from_db()
    return req


def _page(client, user, req):
    client.force_login(user)
    return client.get(reverse("arc_detail", args=[req.pk])).content.decode()


def _rule(code, note="", threshold=None, unit=""):
    return SimpleNamespace(
        name="Patio",
        permit_rule=code,
        permit_note=note,
        permit_citation="",
        permit_threshold=threshold,
        permit_unit=unit,
    )


# --- The rule itself ------------------------------------------------------------------------


def test_the_choice_follows_always_needed():
    codes = [code for code, _label in permits.RULE_CHOICES]
    assert codes.index(permits.SOMETIMES) == codes.index(permits.ALWAYS) + 1
    assert dict(permits.RULE_CHOICES)[permits.SOMETIMES] == (
        "Sometimes needed: check with the township for your project"
    )
    assert permits.SOMETIMES in permits.RULES


def test_assess_gives_a_check_finding_named_for_the_kind():
    found = permits.assess(_rule(permits.SOMETIMES, note="Ask first."), None)
    assert found.status == "check" and found.phrase == "Patio" and found.note == "Ask first."
    # A size given changes nothing: the rule is advice only.
    assert permits.assess(_rule(permits.SOMETIMES), "9999").status == "check"


def test_the_summary_keeps_check_out_of_every_requirement():
    rules = {"Patio": _rule(permits.SOMETIMES, note="Ask first.")}
    summary = permits.summarize(["Patio"], {}, rules)
    assert [f.name for f in summary.check] == ["Patio"]
    assert summary.required == [] and summary.required_names == []
    assert summary.needed == [] and summary.maybe == [] and summary.not_needed == []
    assert summary.likely is False and summary.flagged is False
    assert summary.check_text == "Patio"
    assert summary.short == "Check with the township: Patio"
    assert summary.advice_text == OWNER_ADVICE
    assert summary.check_notes == [("Patio", "Ask first.")]
    assert summary.notes == []  # the requirement's notes stay the requirement's


def test_short_shows_the_check_only_when_nothing_is_needed_or_may_be():
    fence = SimpleNamespace(**{**vars(_rule(permits.ALWAYS)), "name": "Fence"})
    size_rule = _rule(permits.ABOVE_SIZE, threshold=Decimal("144"), unit="sq ft")
    shed = SimpleNamespace(**{**vars(size_rule), "name": "Shed"})
    rules = {"Patio": _rule(permits.SOMETIMES), "Fence": fence, "Shed": shed}
    assert permits.summarize(["Patio", "Fence"], {}, rules).short == "Permit likely: Fence"
    assert permits.summarize(["Patio", "Shed"], {}, rules).short.startswith(
        "Permit may be needed: Shed"
    )
    both = permits.summarize(["Patio", "Fence"], {}, rules)
    assert both.required_names == ["Fence"] and both.check_names == ["Patio"]


def test_the_rule_sentence_tells_the_owner_to_check_with_the_note():
    assert permits.rule_sentence(_rule(permits.SOMETIMES)) == (
        "A township permit is sometimes needed. Check with the township for your specific project."
    )
    assert permits.rule_sentence(_rule(permits.SOMETIMES, note="Ask first.")) == (
        "A township permit is sometimes needed. Check with the township for your specific "
        "project. Ask first."
    )


# --- Approval is never held up --------------------------------------------------------------


def test_decide_gives_full_approval_with_no_permit_on_file(w, kinds):
    req = _req(w, ["Patio"])
    assert services.permit_gap(req) == [] and services.permit_required_kinds(req) == []
    decision = services.decide(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED and decision.outcome == ArcState.APPROVED


def test_a_needed_kind_beside_it_still_requires_its_permit(w, kinds):
    req = _req(w, ["Patio", "Fence"])
    with pytest.raises(services.ArcError, match="township permit for Fence"):
        services.decide(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    assert services.permit_gap(req) == ["Fence"]


def test_deemed_approval_is_full_for_a_sometimes_kind(w, kinds):
    req = _req(w, ["Patio"])
    assert services.apply_deemed_approvals(timezone.localdate() + timedelta(days=60)) == 1
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED


# --- What people read -----------------------------------------------------------------------


def test_the_owner_reads_check_with_the_township_and_the_note(client, w, kinds):
    req = _req(w, ["Patio"])
    page = _page(client, w["owner"], req)
    assert OWNER_ADVICE in page and "Larger patios may need a zoning permit." in page
    assert "The board requires a township permit" not in page
    assert REVIEWER_BADGE not in page
    assert 'data-testid="arc-permit-section"' not in page  # nothing to upload


def test_the_request_form_help_says_to_check(client, w, kinds):
    form = ProjectForm(initial={"project_types": ["Patio"]})
    notes = {n["name"]: n for n in form.type_notes}
    assert notes["Patio"]["permit"] == (
        "A township permit is sometimes needed. Check with the township for your specific "
        "project. Larger patios may need a zoning permit."
    )
    assert notes["Patio"]["permit_citation"] == "Township code 4.2"
    req = _req(w, ["Patio"], state=ArcState.DRAFT)
    client.force_login(w["owner"])
    page = client.get(reverse("arc_edit", args=[req.pk])).content.decode()
    assert "Check with the township for your specific project." in page
    assert OWNER_ADVICE in page


@pytest.mark.parametrize("who", ["reviewer", "board"])
def test_the_committee_and_board_see_the_owner_was_told(client, w, kinds, who):
    req = _req(w, ["Patio"])
    page = _page(client, w[who], req)
    assert REVIEWER_BADGE in page and "does not hold up the approval" in page
    assert "Permit required" not in page
    list_page = client.get(reverse("arc_list"), {"show": "open"}).content.decode()
    # The list has the short label (it must fit a phone); the request page and the CSV have it in full.
    assert "Permit sometimes needed</span>" in list_page
    assert 'data-testid="arc-permit-advice-badge"' in list_page
    assert 'data-testid="arc-permit-badge"' not in list_page
    csv = client.get(reverse("arc_list"), {"show": "open", "export": "csv"}).content.decode()
    assert REVIEWER_BADGE in csv


def test_the_required_filter_leaves_sometimes_out(client, w, kinds):
    advice = _req(w, ["Patio"])
    needed = _req(w, ["Fence"])
    with system_access("test"):
        assert services.permit_required_ids(ArcRequest.objects.all()) == [needed.pk]
    client.force_login(w["reviewer"])
    page = without_waiting_strip(
        client.get(reverse("arc_list"), {"show": "open", "permit": "required"}).content.decode()
    )
    assert f"/arc/{needed.pk}/" in page and f"/arc/{advice.pk}/" not in page


def test_another_owner_cannot_see_the_request(client, w, kinds):
    req = _req(w, ["Patio"])
    other = make_member(lots=[LotFactory()])
    client.force_login(other)
    assert client.get(reverse("arc_detail", args=[req.pk])).status_code == 404
    page = client.get(reverse("arc_list"), {"mine": "1"}).content.decode()
    assert f"/arc/{req.pk}/" not in page and REVIEWER_BADGE not in page


# --- The board's settings -------------------------------------------------------------------


def test_the_board_sets_the_rule_and_reads_plain_help(client, w, kinds):
    client.force_login(w["board"])
    page = client.get(reverse("arc_project_types")).content.decode()
    assert 'value="sometimes"' in page
    assert "Sometimes needed: check with the township for your project" in page
    assert '"Sometimes needed" is advice only' in page
    assert "Permit: sometimes needed (advice only)" in page
    saved = services.save_project_type(
        name="Deck",
        permit_rule=permits.SOMETIMES,
        permit_threshold="12",
        permit_unit="sq ft",
        permit_note="Ask the zoning office.",
        actor=w["board"],
    )
    assert saved.permit_rule == "sometimes" and saved.permit_threshold is None
    assert saved.permit_unit == "" and saved.permit_note == "Ask the zoning office."
    event = AuditEvent.objects.filter(action="arc.project_type_saved").latest("pk")
    assert event.metadata["permit_rule"] == "sometimes"


def test_only_arc_configure_sets_the_rule(w, kinds):
    from django.core.exceptions import PermissionDenied

    with pytest.raises(PermissionDenied):
        services.save_project_type(name="Deck", permit_rule=permits.SOMETIMES, actor=w["owner"])


def test_the_setup_wizard_names_the_choice():
    from community import setup

    step = next(s for s in setup.STEPS if s.key == "arc")
    assert "sometimes needed as advice only" in step.intro
