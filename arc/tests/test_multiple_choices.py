"""0.71.0: several kinds of project and several places in one request."""

import importlib
from unittest import mock

import pytest
from django.apps import apps
from django.urls import reverse
from django.utils import timezone

from arc import choices, services, signoffs
from arc.models import ArcProjectType, ArcRequest, ArcRequestRevision
from arc.views import NewRequestForm, ProjectForm
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    lot, other_lot = LotFactory(street_address="12 Oak Creek Drive"), LotFactory()
    for name in ("Patio", "Hot tub", "Fence"):
        ArcProjectType.objects.update_or_create(name=name, defaults={"active": True})
    owner = make_member(lots=[lot])
    return {
        "lot": lot,
        "owner": owner,
        "stranger": make_member(lots=[other_lot]),
        "reviewer": make_member(roles=[Role.ARC_REVIEWER]),
        "board": make_member(board=True),
    }


def _post(client, w, **extra):
    data = {
        "lot": w["lot"].pk,
        "project_types": ["Patio", "Hot tub"],
        "locations": ["side", "rear"],
        "title": "Patio and hot tub",
        "description": "Paver patio with a spa",
        "planned_start": timezone.localdate().isoformat(),
        **extra,
    }
    return client.post(reverse("arc_list") + "?mine=1", data)


# --- Wording ------------------------------------------------------------------------------


def test_display_wording():
    assert choices.join_locations(["side", "rear"]) == "Side and back"
    assert choices.join_locations(["front", "side", "rear"]) == "Front, side and back"
    assert choices.join_locations(["rear"]) == "Back"
    assert choices.location_codes(["rear", "side"]) == ["side", "rear"]  # the form's order
    assert choices.join_types(["Patio", "Hot tub"]) == "Patio, hot tub"
    assert choices.join_types(["Fence", "HVAC unit"]) == "Fence, HVAC unit"
    assert choices.join_types([]) == "" and choices.join_locations([]) == ""


# --- Form validation ---------------------------------------------------------------------


def test_form_needs_at_least_one_place_and_one_kind(w):
    form = NewRequestForm(
        {"lot": w["lot"].pk, "title": "t", "description": "d", "planned_start": "2027-04-01"},
        user=w["owner"],
    )
    assert not form.is_valid()
    assert "Check at least one kind of project." in form.errors["project_types"]
    assert "Check at least one place on your property." in form.errors["locations"]


def test_form_accepts_only_known_values(w):
    base = {"title": "t", "description": "d", "planned_start": "2027-04-01"}
    bad_type = ProjectForm({**base, "project_types": ["Moat"], "locations": ["rear"]})
    assert not bad_type.is_valid() and "project_types" in bad_type.errors
    bad_place = ProjectForm({**base, "project_types": ["Fence"], "locations": ["roof"]})
    assert not bad_place.is_valid() and "locations" in bad_place.errors
    ok = ProjectForm({**base, "project_types": ["Fence", "Patio"], "locations": ["side", "rear"]})
    assert ok.is_valid(), ok.errors
    assert ok.cleaned_data["project_types"] == ["Fence", "Patio"]


def test_service_refuses_unknown_values(w):
    kw = {"lot": w["lot"], "title": "x", "description": "y", "actor": w["owner"]}
    with pytest.raises(services.ArcError):
        services.create_request(project_types=["Fence", "Moat"], locations=["rear"], **kw)
    with pytest.raises(services.ArcError):
        services.create_request(project_types=["Fence"], locations=["roof"], **kw)


def test_other_detail_kept_only_when_other_is_ticked(w):
    kw = {"lot": w["lot"], "title": "x", "description": "y", "actor": w["owner"]}
    req = services.create_request(
        project_types=["Fence"], locations=["side", "other"], location_detail="by the pond", **kw
    )
    assert req.location_detail == "by the pond" and req.locations == ["side", "other"]
    req = services.create_request(
        project_types=["Fence"], locations=["side"], location_detail="by the pond", **kw
    )
    assert req.location_detail == ""


# --- The pages ---------------------------------------------------------------------------


def test_new_request_form_is_tick_boxes_with_big_targets(client, w):
    client.force_login(w["owner"])
    page = client.get(reverse("arc_list"), {"mine": "1"}).content.decode()
    for name in ("Patio", "Hot tub", "Fence"):
        assert f'name="project_types" value="{name}"' in page
    assert page.count('type="checkbox" name="locations"') == 4
    assert 'class="choice tap-choice"' in page
    assert 'data-show-if="locations=other"' in page
    assert "<legend>Kind of project" in page and "<legend>Where on your property" in page


def test_create_show_and_edit_with_several_choices(client, w):
    client.force_login(w["owner"])
    response = _post(client, w)
    assert response.status_code == 302
    req = ArcRequest.objects.for_user(w["owner"]).get(title="Patio and hot tub")
    assert req.project_types == ["Patio", "Hot tub"] and req.locations == ["side", "rear"]
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert "Patio, hot tub" in page and "Side and back" in page
    # The edit page is filled in with the earlier choices.
    edit = client.get(reverse("arc_edit", args=[req.pk])).content.decode()
    assert edit.count("checked") >= 4
    changed = client.post(
        reverse("arc_edit", args=[req.pk]),
        {
            "project_types": ["Patio"],
            "locations": ["rear"],
            "title": "Patio and hot tub",
            "description": "Paver patio with a spa",
            "planned_start": timezone.localdate().isoformat(),
        },
    )
    assert changed.status_code == 302
    req.refresh_from_db()
    assert (req.project_types, req.locations) == (["Patio"], ["rear"])
    # The earlier choices are kept on an append-only revision.
    rev = ArcRequestRevision.objects.get(request=req)
    assert rev.types_display == "Patio, hot tub" and rev.locations_display == "Side and back"
    assert "Patio, hot tub" in client.get(reverse("arc_detail", args=[req.pk])).content.decode()


def test_form_without_a_choice_shows_the_errors_and_keeps_input(client, w):
    client.force_login(w["owner"])
    response = _post(client, w, project_types=[], locations=[], title="Typed 7731")
    page = response.content.decode()
    assert response.status_code == 200 and "Typed 7731" in page
    assert "Check at least one kind of project." in page
    assert "Check at least one place on your property." in page
    with system_access("t"):
        assert not ArcRequest.objects.filter(title="Typed 7731").exists()


def test_cross_owner_access_is_unchanged(client, w):
    req = services.create_request(
        lot=w["lot"],
        title="Fence",
        description="x",
        project_types=["Fence"],
        locations=["rear"],
        actor=w["owner"],
    )
    client.force_login(w["stranger"])
    assert client.get(reverse("arc_detail", args=[req.pk])).status_code == 404
    assert client.get(reverse("arc_edit", args=[req.pk])).status_code == 404
    assert client.post(reverse("arc_edit", args=[req.pk]), {"title": "x"}).status_code == 404
    client.force_login(w["reviewer"])
    assert client.get(reverse("arc_detail", args=[req.pk])).status_code == 200
    assert client.get(reverse("arc_edit", args=[req.pk])).status_code == 403


def test_reviewer_list_csv_and_search_use_the_lists(client, w):
    services.create_request(
        lot=w["lot"],
        title="Backyard project",
        description="x",
        project_types=["Patio", "Hot tub"],
        locations=["side", "rear"],
        actor=w["owner"],
    )
    client.force_login(w["board"])
    csv = client.get(reverse("arc_list"), {"export": "csv", "show": "all"})
    body = csv.content.decode()
    assert "Where" in body and "Patio, hot tub" in body and "Side and back" in body
    from core import search

    areas = search.search(w["reviewer"], "hot tub")
    assert any(r.title for a in areas for r in a.results if "Backyard" in r.title)


def test_neighbor_page_and_printed_form_show_every_choice(client, w):
    req = services.create_request(
        lot=w["lot"],
        title="Backyard project",
        description="x",
        project_types=["Patio", "Hot tub"],
        locations=["side", "rear", "other"],
        location_detail="by the pond",
        actor=w["owner"],
    )
    captured = {}
    with mock.patch("arc.form_pdf.draw_form", side_effect=lambda d: captured.update(d) or b"%PDF"):
        signoffs.signoff_form_pdf(req)
    ticked = [label for label, on in captured["types"] if on]
    assert "Patio" in ticked or captured["other_type"]
    assert [lbl for lbl, on in captured["locations"] if on] == [
        "Side",
        "Rear",
        "Other",
    ]
    assert "Hot tub" in (captured["other_type"] + " ".join(ticked))


# --- The migration and old rows ----------------------------------------------------------


def test_old_single_values_read_as_one_item_lists_and_migrate(w):
    req = services.create_request(
        lot=w["lot"],
        title="Old",
        description="x",
        project_types=["Fence"],
        locations=["rear"],
        actor=w["owner"],
    )
    # A row as the earlier release stored it: single columns only.
    with system_access("t"):
        ArcRequest.objects.filter(pk=req.pk).update(
            project_type="Fence", location="side", project_types=[], locations=[]
        )
        old = ArcRequest.objects.get(pk=req.pk)
        assert (old.type_names, old.location_codes) == (["Fence"], ["side"])  # before the copy
        migration = importlib.import_module("arc.migrations.0016_carry_single_values_to_lists")
        migration.carry_over(apps, None)
        old.refresh_from_db()
    assert (old.project_types, old.locations) == (["Fence"], ["side"])
    assert old.types_display == "Fence" and old.locations_display == "Side"


def test_old_revision_reads_as_one_item_lists(w):
    req = services.create_request(
        lot=w["lot"],
        title="Old",
        description="x",
        project_types=["Fence"],
        locations=["rear"],
        actor=w["owner"],
    )
    with system_access("t"):
        rev = ArcRequestRevision.objects.create(
            request=req,
            edited_by=w["owner"],
            title="Old",
            description="x",
            project_type="Fence",
            location="rear",
        )
    assert rev.type_names == ["Fence"] and rev.location_codes == ["rear"]
    assert rev.locations_display == "Back"


def test_editing_an_old_request_starts_from_its_single_values(w):
    req = services.create_request(
        lot=w["lot"],
        title="Old",
        description="x",
        project_types=["Fence"],
        locations=["rear"],
        actor=w["owner"],
    )
    with system_access("t"):
        ArcRequest.objects.filter(pk=req.pk).update(
            project_type="Fence", location="side", project_types=[], locations=[]
        )
    with system_access("t"):
        req = ArcRequest.objects.get(pk=req.pk)
        services.edit_request(req, actor=w["owner"], title="Renamed")
        req.refresh_from_db()
    assert (req.type_names, req.location_codes, req.title) == (["Fence"], ["side"], "Renamed")
