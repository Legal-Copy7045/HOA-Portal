"""0.73.0: township permit rules per kind of project, the size question, the
hint for owners and reviewers, the list filter, and the compact form."""

from decimal import Decimal
from pathlib import Path

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from arc import services
from arc.models import ArcProjectType, ArcRequest
from arc.tests import test_arc
from arc.views import ProjectForm
from audit.models import AuditEvent
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db

w = test_arc.w


@pytest.fixture
def kinds(w):
    def make(name, **fields):
        return ArcProjectType.objects.update_or_create(
            name=name, defaults={"active": True, **fields}
        )[0]

    return {
        "fence": make(
            "Fence",
            permit_rule="always",
            permit_note="Apply at the township office.",
            permit_citation="Township code 12.3",
        ),
        "shed": make(
            "Shed", permit_rule="above_size", permit_threshold=Decimal("144"), permit_unit="sq ft"
        ),
        "play": make("Play equipment", permit_rule="none"),
        "paint": make("Paint"),  # no rule: unknown, the board decides
    }


def _req(w, types, sizes=None, *, draft=False):
    """A request; sent on by default (an owner may hold only a few drafts)."""
    req = services.create_request(
        lot=w["lot"],
        title="Project",
        description="Details",
        project_types=types,
        project_sizes=sizes,
        actor=w["owner"],
    )
    if not draft:
        with system_access("test"):
            ArcRequest.objects.filter(pk=req.pk).update(state="submitted")
        req.refresh_from_db()
    return req


# --- Rule outcomes ---------------------------------------------------------------------------


def test_rule_outcomes(w, kinds):
    def hint(types, sizes=None):
        return services.permit_summary(_req(w, types, sizes))

    assert hint(["Paint"]).flagged is False  # unknown: no hint
    assert hint(["Play equipment"]).flagged is False and hint(["Play equipment"]).not_needed
    assert hint(["Fence"]).likely_text == "Fence"
    assert hint(["Shed"], {"Shed": "143.99"}).flagged is False
    assert hint(["Shed"], {"Shed": "144"}).flagged is False  # at the limit is not above it
    assert hint(["Shed"], {"Shed": "144.01"}).likely_text == "Shed (over 144 sq ft)"
    missing = hint(["Shed"])
    assert not missing.likely and missing.maybe_text == "Shed (over 144 sq ft; size not given)"
    both = hint(["Fence", "Shed", "Paint"], {"Shed": "200"})
    assert both.likely_text == "Fence; Shed (over 144 sq ft)"
    assert both.notes == [("Fence", "Apply at the township office.")]


def test_sizes_are_kept_only_where_a_size_rule_exists_and_must_be_numbers(w, kinds):
    req = _req(w, ["Fence", "Shed"], {"Fence": "40", "Shed": "150.50", "Paint": "9"})
    assert req.project_sizes == {"Shed": "150.5"}
    for bad in ("big", "0", "-3", "1e9"):
        with pytest.raises(services.ArcError):
            _req(w, ["Shed"], {"Shed": bad})


def test_editing_keeps_the_earlier_size_on_the_revision(w, kinds):
    req = _req(w, ["Shed"], {"Shed": "100"}, draft=True)
    services.edit_request(req, actor=w["owner"], project_sizes={"Shed": "200"})
    req.refresh_from_db()
    assert req.project_sizes == {"Shed": "200"} and req.permit_summary.likely
    assert req.revisions.get().project_sizes == {"Shed": "100"}


# --- Who may set the rules -------------------------------------------------------------------


def test_only_arc_configure_sets_rules(client, w, kinds):
    kind = kinds["paint"]
    data = {"pk": kind.pk, "name": "Paint", "active": "on", "permit_rule": "always"}
    for who in ("owner", "reviewer", "manager", "stranger"):
        client.force_login(w[who])
        assert client.post(reverse("arc_project_types"), data).status_code == 403, who
        with pytest.raises(PermissionDenied):
            services.save_project_type(
                name="Paint", permit_rule="always", project_type=kind, actor=w[who]
            )
    kind.refresh_from_db()
    assert kind.permit_rule == ""
    client.force_login(w["board"])
    assert client.post(reverse("arc_project_types"), data).status_code == 302
    kind.refresh_from_db()
    assert kind.permit_rule == "always"


def test_saving_a_rule_validates_and_is_audited(client, w, kinds):
    kind = kinds["paint"]

    def save(**kw):
        return services.save_project_type(name="Paint", project_type=kind, actor=w["board"], **kw)

    with pytest.raises(services.ArcError):
        save(permit_rule="maybe")  # not a rule ("sometimes" is one since 0.81.0)
    with pytest.raises(services.ArcError):
        save(permit_rule="above_size", permit_threshold="", permit_unit="sq ft")
    with pytest.raises(services.ArcError):
        save(permit_rule="above_size", permit_threshold="100", permit_unit="acres")
    save(
        permit_rule="above_size",
        permit_threshold="100",
        permit_unit="sq ft",
        permit_note="  See   the office ",
        permit_citation="Township code 7.1",
    )
    kind.refresh_from_db()
    assert (kind.permit_threshold, kind.permit_unit, kind.permit_note) == (
        Decimal("100"),
        "sq ft",
        "See the office",
    )
    save(
        permit_rule="none", permit_threshold="100", permit_unit="sq ft"
    )  # a size means nothing here
    kind.refresh_from_db()
    assert kind.permit_threshold is None and kind.permit_unit == ""
    event = AuditEvent.objects.filter(action="arc.project_type_saved").latest("pk")
    assert event.metadata["permit_rule"] == "none"


def test_the_board_page_shows_the_rules(client, w, kinds):
    client.force_login(w["board"])
    page = client.get(reverse("arc_project_types")).content.decode()
    assert "Township permit rules" in page and "Permit: above 144 sq ft" in page
    assert "Permit: always needed" in page and "Permit rule not set" in page
    assert "you can change it here" in page  # the guidance text is editable


# --- The form and the hint -------------------------------------------------------------------


def _post(client, w, **extra):
    data = {
        "lot": w["lot"].pk,
        "project_types": ["Fence", "Shed"],
        "locations": ["rear"],
        "title": "Backyard",
        "description": "A fence and a shed",
        "planned_start": timezone.localdate().isoformat(),
        **extra,
    }
    return client.post(reverse("arc_list") + "?mine=1", data)


def test_the_form_asks_for_the_size_of_a_kind_with_a_size_rule(client, w, kinds):
    client.force_login(w["owner"])
    page = client.get(reverse("arc_list"), {"mine": "1"}).content.decode()
    assert f'name="size_{kinds["shed"].pk}"' in page
    assert f'name="size_{kinds["fence"].pk}"' not in page
    # Ticked but no size: refused, naming the kind.
    assert _post(client, w).status_code == 200
    with system_access("test"):
        assert not ArcRequest.objects.exists()
    response = _post(client, w, **{f"size_{kinds['shed'].pk}": "150"})
    assert response.status_code == 302
    with system_access("test"):
        req = ArcRequest.objects.get()
    assert req.project_sizes == {"Shed": "150"}
    # Not ticked: no size needed.
    assert _post(client, w, project_types=["Fence"]).status_code == 302


def test_the_owner_and_reviewers_see_the_same_plain_hint(client, w, kinds):
    req = _req(w, ["Fence", "Shed"], {"Shed": "150"})
    for who in ("owner", "reviewer", "board"):
        client.force_login(w[who])
        page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
        assert "The board requires a township permit for Fence and Shed before" in page or (
            "The board requires a township permit for Fence, Shed before" in page
        ), who
        assert "Apply at the township office." in page and "pending the permit" in page
    small = _req(w, ["Shed"], {"Shed": "100"})
    client.force_login(w["owner"])
    assert (
        "The board requires a township permit"
        not in client.get(reverse("arc_detail", args=[small.pk])).content.decode()
    )


def test_the_edit_page_shows_the_hint_and_keeps_the_size(client, w, kinds):
    req = _req(w, ["Shed"], {"Shed": "150"}, draft=True)
    client.force_login(w["owner"])
    page = client.get(reverse("arc_edit", args=[req.pk])).content.decode()
    assert "The board requires a township permit for Shed before" in page and 'value="150' in page


def test_guidance_lists_only_the_ticked_kinds_once_something_is_ticked(w, kinds):
    kinds["fence"].guidance = "Plot plan."
    kinds["fence"].save()
    form = ProjectForm(initial={"project_types": ["Fence"]})
    notes = {n["name"]: n for n in form.type_notes}
    assert notes["Fence"]["hidden"] is False and notes["Shed"]["hidden"] is True
    assert notes["Play equipment"]["permit"] == "A township permit is not needed."
    assert notes["Shed"]["permit"] == "A township permit is needed above 144 sq ft."
    assert all(
        not n["hidden"] for n in ProjectForm().type_notes
    )  # none ticked: all, JavaScript narrows


# --- The list and its filter -----------------------------------------------------------------


def test_the_reviewer_list_flags_and_filters(client, w, kinds):
    likely = _req(w, ["Fence"])
    unlikely = _req(w, ["Paint"])
    client.force_login(w["reviewer"])
    page = client.get(reverse("arc_list"), {"show": "open"}).content.decode()
    assert page.count('data-testid="arc-permit-badge"') == 1 and "Permit required" in page
    assert 'data-testid="arc-permit-filter"' in page
    page = client.get(reverse("arc_list"), {"show": "open", "permit": "likely"}).content.decode()
    assert likely.title in page and f"/arc/{likely.pk}/" in page
    assert f"/arc/{unlikely.pk}/" not in page
    # CSV honors the filter.
    csv = client.get(
        reverse("arc_list"), {"show": "open", "permit": "likely", "export": "csv"}
    ).content.decode()
    assert f"ARC-{likely.pk}" in csv and f"ARC-{unlikely.pk}" not in csv


def test_owners_do_not_get_the_filter_or_another_owners_requests(client, w, kinds):
    mine = _req(w, ["Fence"])
    other = make_member(lots=[LotFactory()])
    client.force_login(other)
    assert client.get(reverse("arc_detail", args=[mine.pk])).status_code == 404
    client.force_login(w["owner"])
    page = client.get(reverse("arc_list"), {"mine": "1", "permit": "likely"}).content.decode()
    assert 'data-testid="arc-permit-filter"' not in page and "arc-permit-badge" not in page


# --- Layout (HTML parts; the look is a manual check) -----------------------------------------


def test_choice_groups_are_fieldsets_in_a_grid(client, w, kinds):
    client.force_login(w["owner"])
    page = client.get(reverse("arc_list"), {"mine": "1"}).content.decode()
    assert page.count('class="choice-grid"') == 2
    for legend in ("Kind of project", "Where on your property"):
        assert f"<legend>{legend}" in page
    # Each box is inside its label, and labels follow the options in order.
    assert page.index("Fence</span>") < page.index("Shed</span>")
    css = Path("static/css/site.css").read_text()
    assert "repeat(4, minmax(0, 1fr))" in css and "repeat(2, minmax(0, 1fr))" in css
    assert "min-height: 44px" in css


def test_permit_fields_are_in_the_wizard_and_catalogue(client, w):
    client.force_login(w["board"])
    page = client.get(reverse("setup_step", args=["arc"])).content.decode()
    assert "Township permit rules by kind of project" in page
