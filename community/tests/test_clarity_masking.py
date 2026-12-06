"""Microsoft Clarity masking choices (0.79.0; owner 2026-12-05: "dial down the
security level for clarity, or at least give me options to set").

"Strict" (the default) masks all text and everything typed. "Show the
portal's own wording" adds ``data-clarity-unmask="True"`` only on elements
that hold the portal's fixed wording; every record value (a person's name, a
home's address, an amount) stays inside masked elements, and every input,
select and textarea stays masked. Fictional data only.
"""

from __future__ import annotations

import datetime
import html
from html.parser import HTMLParser
from unittest import mock

import pytest
from django import forms
from django.template import Context, Template
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import clarity
from community.models import CommunityProfile, Role
from community.tests.factories import LotFactory, make_member
from core import request_cache
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

PROJECT = "abcd1234ef"
NAME = "Quincy Fictionalson"
ADDRESS = "17 Imaginary Heron Way"
AMOUNT_CENTS = 98765
AMOUNTS = ("987.65", "98765")
UNMASK = 'data-clarity-unmask="True"'
VOID = {"input", "br", "img", "meta", "link", "hr", "source", "wbr", "area", "col", "base"}
FIELDS = {"input", "select", "textarea"}
ALLOWED_TAGS = {"span", "a", "button", "h2", "h3", "summary", "label", "div", "legend"}


def _set(*, enabled=True, masking=clarity.STRICT):
    CommunityProfile.objects.update_or_create(
        pk=CommunityProfile.get().pk,
        defaults={
            "clarity_enabled": enabled,
            "clarity_project_id": PROJECT,
            "clarity_masking": masking,
        },
    )


class _Unmasked(HTMLParser):
    """Collects each unmasked element's tag, own text (with its children's)
    and any form field inside it."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, bool]] = []
        self.found: list[dict] = []
        self.open: list[dict] = []
        self.fields_inside = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        unmask = attrs.get("data-clarity-unmask") == "True"
        if self.open and tag in FIELDS:
            self.fields_inside += 1
        if unmask:
            if tag in FIELDS:
                self.fields_inside += 1
            item = {"tag": tag, "text": "", "attrs": attrs}
            self.found.append(item)
            self.open.append(item)
        if tag not in VOID:
            self.stack.append((tag, unmask))

    def handle_endtag(self, tag):
        while self.stack:
            name, unmask = self.stack.pop()
            if unmask:
                self.open.pop()
            if name == tag:
                break

    def handle_data(self, data):
        for item in self.open:
            item["text"] += data


def _unmasked(body: str) -> _Unmasked:
    parser = _Unmasked()
    parser.feed(body)
    return parser


def _assert_safe(body: str, *record_values: str):
    parsed = _unmasked(body)
    assert parsed.fields_inside == 0, "an input, select or textarea sits in an unmasked element"
    for item in parsed.found:
        assert item["tag"] in ALLOWED_TAGS, item
        assert item["tag"] not in {"h1", "title", "nav", "main", "body", "section", "table"}
        text = html.unescape(item["text"])
        for value in record_values:
            assert value not in text, (value, item)
    assert 'data-clarity-mask="True"' in body
    return parsed


@pytest.fixture
def people():
    lot = LotFactory(street_address=ADDRESS)
    owner = make_member(lots=[lot])
    board = make_member(board=True, lots=[LotFactory(street_address="4 Pretend Court")])
    for user in (owner, board):
        with system_access("test"):
            user.person.display_name = NAME
            user.person.save()
    from ledger import services as ledger
    from ledger.models import EntryKind

    ledger.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=AMOUNT_CENTS,
        description="Gate repair share",
        posted_on=timezone.localdate() - datetime.timedelta(days=10),
        actor=SYSTEM,
    )
    return {"owner": owner, "board": board, "lot": lot}


# --- The choice: saved, audited, the board told; who may change it ------------------------


def test_strict_is_the_default():
    assert CommunityProfile.get().clarity_masking == clarity.STRICT
    assert clarity.masking() == clarity.STRICT


def test_a_board_member_chooses_the_wording_mode_audited_and_board_told(
    client, django_capture_on_commit_callbacks
):
    board = make_member(board=True, lots=[LotFactory()])
    client.force_login(board)
    with (
        mock.patch("community.tasks.notify_board.defer") as told,
        django_capture_on_commit_callbacks(execute=True),
    ):
        response = client.post(
            reverse("clarity_settings"),
            {"project_id": PROJECT, "masking": clarity.WORDING},
        )
    assert response.status_code == 302
    assert CommunityProfile.get().clarity_masking == clarity.WORDING
    kinds = [c.kwargs["kind"] for c in told.call_args_list]
    assert "clarity_masking_changed" in kinds
    event = AuditEvent.objects.filter(
        action="community.clarity_changed", metadata__setting="clarity_masking"
    ).get()
    assert event.metadata == {"setting": "clarity_masking", "masking": clarity.WORDING}


def test_the_board_email_names_the_masking_setting(mailoutbox):
    from community.tasks import notify_board

    make_member(board=True, lots=[LotFactory()])
    notify_board(kind="clarity_masking_changed")
    assert mailoutbox
    message = mailoutbox[-1]
    assert "masking" in message.subject.lower()
    assert "masking setting" in message.body
    assert reverse("clarity_settings") in message.body


def test_the_sysadmin_may_choose_it(client):
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    with mock.patch("community.tasks.notify_board.defer"):
        client.post(reverse("clarity_settings"), {"project_id": "", "masking": clarity.WORDING})
    assert CommunityProfile.get().clarity_masking == clarity.WORDING


@pytest.mark.parametrize("who", ["owner", "manager", "auditor", "arc"])
def test_others_may_not_change_masking(client, who):
    roles = {"manager": [Role.MANAGER], "auditor": [Role.AUDITOR], "arc": [Role.ARC_REVIEWER]}
    user = make_member(lots=[LotFactory()], roles=roles.get(who, []))
    client.force_login(user)
    response = client.post(
        reverse("clarity_settings"), {"project_id": PROJECT, "masking": clarity.WORDING}
    )
    assert response.status_code == 403
    assert CommunityProfile.get().clarity_masking == clarity.STRICT
    assert not AuditEvent.objects.filter(action="community.clarity_changed").exists()
    with pytest.raises(Exception):  # noqa: B017 - PermissionDenied from core.policy
        clarity.save(enabled=False, project_id="", masking=clarity.WORDING, actor=user)
    assert CommunityProfile.get().clarity_masking == clarity.STRICT


@pytest.mark.parametrize("bad", ["relaxed", "balanced", "everything", "<b>"])
def test_only_the_two_choices_are_taken(bad):
    board = make_member(board=True, lots=[LotFactory()])
    with pytest.raises(clarity.ClarityError):
        clarity.save(enabled=False, project_id="", masking=bad, actor=board)
    assert CommunityProfile.get().clarity_masking == clarity.STRICT


def test_an_unknown_stored_value_reads_as_strict():
    CommunityProfile.objects.filter(pk=CommunityProfile.get().pk).update(clarity_masking="relaxed")
    assert clarity.masking() == clarity.STRICT


def test_saving_without_a_masking_choice_keeps_it():
    board = make_member(board=True, lots=[LotFactory()])
    _set(enabled=False, masking=clarity.WORDING)
    with mock.patch("community.tasks.notify_board.defer"):
        clarity.save(enabled=True, project_id=PROJECT, actor=board)
    assert CommunityProfile.get().clarity_masking == clarity.WORDING


def test_the_settings_page_offers_the_choice_and_names_the_dashboard_mode(client):
    client.force_login(make_member(board=True, lots=[LotFactory()]))
    page = html.unescape(client.get(reverse("clarity_settings")).content.decode())
    assert 'data-testid="clarity-masking"' in page
    assert 'value="strict" checked' in page
    assert "Show the portal's own wording" in page
    assert 'data-testid="clarity-dashboard-mode"' in page
    assert "leave Settings, Masking on Strict" in page
    # No choice that would send residents' details to Microsoft.
    for word in ("Relaxed", "Balanced", "Show everything"):
        assert word not in page


# --- Strict: nothing unmasked ----------------------------------------------------------------


@pytest.mark.parametrize("who", ["owner", "board"])
def test_strict_renders_no_unmask_anywhere(client, people, who):
    _set(masking=clarity.STRICT)
    client.force_login(people[who])
    for name in ("home", "help", "calendar"):
        body = client.get(reverse(name)).content.decode()
        assert "data-clarity-unmask" not in body, name


def test_switched_off_renders_no_unmask_even_in_the_wording_mode(client, people):
    _set(enabled=False, masking=clarity.WORDING)
    client.force_login(people["owner"])
    body = client.get(reverse("home")).content.decode()
    assert "data-clarity" not in body


# --- The wording mode: only fixed wording, never a record value -----------------------------


def test_homeowner_dashboard_shows_menus_and_masks_the_records(client, people):
    _set(masking=clarity.WORDING)
    client.force_login(people["owner"])
    response = client.get(reverse("home"))
    body = response.content.decode()
    assert 'data-clarity-id="abcd1234ef"' in body
    assert html.unescape(body).count(ADDRESS) >= 1  # on the page, but masked
    parsed = _assert_safe(body, NAME, "Quincy", ADDRESS, *AMOUNTS)
    texts = {html.unescape(i["text"]).strip() for i in parsed.found}
    assert "Skip to content" in texts
    assert "My profile" in texts and "Sign out" in texts
    assert any(i["tag"] == "span" for i in parsed.found)  # menu labels


def test_board_dashboard_masks_names_addresses_and_amounts(client, people):
    _set(masking=clarity.WORDING)
    client.force_login(people["board"])
    for mode in ("board", "home"):
        client.post(reverse("ui_mode"), {"mode": mode, "next": "/"})
        body = client.get(reverse("home")).content.decode()
        parsed = _assert_safe(body, NAME, "Quincy", ADDRESS, "4 Pretend Court", *AMOUNTS)
        assert parsed.found


def test_the_board_switch_words_are_shown_but_never_a_count(client, people):
    _set(masking=clarity.WORDING)
    client.force_login(people["board"])
    body = client.get(reverse("home")).content.decode()
    parsed = _unmasked(body)
    for item in parsed.found:
        if "mode-seg-label" in (item["attrs"].get("class") or ""):
            assert not any(ch.isdigit() for ch in item["text"])


def test_an_event_page_masks_its_title_place_and_people(client, people):
    from comms import services as comms

    _set(masking=clarity.WORDING)
    board = people["board"]
    event = comms.create_event(
        title=f"Picnic at {ADDRESS}",
        starts_at=timezone.now() + datetime.timedelta(days=5),
        location=f"Garden of {NAME}",
        actor=board,
    )
    client.force_login(people["owner"])
    response = client.get(reverse("event_detail", args=[event.pk]))
    assert response.status_code == 200
    _assert_safe(response.content.decode(), NAME, ADDRESS, "Picnic")


def test_a_committee_page_masks_its_name_and_members(client, people):
    from governance import services as gov

    _set(masking=clarity.WORDING)
    board = people["board"]
    committee = gov.create_committee(name="Quincy Pond Committee", actor=board)
    gov.appoint_committee_member(committee, person=people["owner"].person, actor=board)
    client.force_login(people["owner"])
    response = client.get(reverse("committee_detail", args=[committee.pk]))
    assert response.status_code == 200
    body = response.content.decode()
    parsed = _assert_safe(body, NAME, "Quincy", ADDRESS, *AMOUNTS)
    assert {"Discussions", "Members"} <= {html.unescape(i["text"]).strip() for i in parsed.found}


def test_a_committee_page_for_someone_else_stays_out_of_scope(client, people):
    """Cross-owner: an owner who is not a member never reaches another
    committee's workspace in either mode (unchanged by the masking choice)."""
    from governance import services as gov

    _set(masking=clarity.WORDING)
    committee = gov.create_committee(name="Private Committee", actor=people["board"])
    outsider = make_member(lots=[LotFactory()])
    client.force_login(outsider)
    response = client.get(reverse("committee_detail", args=[committee.pk]))
    assert response.status_code in (302, 403, 404)
    assert "Private Committee" not in response.content.decode()


def test_page_titles_and_breadcrumbs_stay_masked(client, people):
    _set(masking=clarity.WORDING)
    client.force_login(people["board"])
    body = client.get(reverse("home")).content.decode()
    for tag in ("h1", "title"):
        assert f"<{tag} {UNMASK}" not in body and f"<{tag}{UNMASK}" not in body
    parsed = _unmasked(body)
    assert all(i["tag"] not in {"h1", "title", "nav"} for i in parsed.found)
    assert not any("crumbs" in (i["attrs"].get("class") or "") for i in parsed.found)


def test_a_setting_change_shows_on_the_next_page_load(client, people):
    client.force_login(people["owner"])
    _set(masking=clarity.STRICT)
    assert "data-clarity-unmask" not in client.get(reverse("home")).content.decode()
    _set(masking=clarity.WORDING)
    assert UNMASK in client.get(reverse("home")).content.decode()
    _set(masking=clarity.STRICT)
    assert "data-clarity-unmask" not in client.get(reverse("home")).content.decode()


def test_an_htmx_partial_never_carries_unmask(client, people):
    _set(masking=clarity.WORDING)
    client.force_login(people["owner"])
    body = client.get(reverse("home"), HTTP_HX_REQUEST="true").content.decode()
    assert "data-clarity-unmask" not in body


@pytest.mark.parametrize(
    "name", ["my_account", "documents", "voting", "inbox", "keys_connections", "search"]
)
def test_excluded_pages_load_no_clarity_in_the_wording_mode(client, name):
    _set(masking=clarity.WORDING)
    user = make_member(board=True, lots=[LotFactory()], roles=[Role.SYSADMIN])
    client.force_login(user)
    body = client.get(reverse(name)).content.decode()
    assert "data-clarity" not in body
    assert "js/clarity.js" not in body


# --- Form fields: the class's own label shown, a label set from a record masked ------------


class _Form(forms.Form):
    note = forms.CharField(label="Your note", help_text="A few words.")
    agree = forms.BooleanField(label="I agree", required=False)
    pick = forms.ChoiceField(label="Pick one", choices=[("a", "A")])

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["note"].label = f"Note for {ADDRESS}"  # set from a record
        self.fields["amount"] = forms.CharField(label="$987.65 owed")  # added at run time


def _render_form(unmask: bool) -> str:
    with _cache_scope():
        if unmask:
            request_cache.pin(clarity.UNMASK_FLAG, True)
        return Template("{{ form }}").render(Context({"form": _Form()}))


class _cache_scope:
    def __enter__(self):
        self.token = request_cache._store.set({})

    def __exit__(self, *exc):
        request_cache._store.reset(self.token)


def test_form_labels_from_the_form_class_are_shown_and_record_labels_masked():
    body = _render_form(unmask=True)
    parsed = _assert_safe('<body data-clarity-mask="True">' + body + "</body>", ADDRESS, "987")
    texts = {html.unescape(i["text"]).strip().rstrip("*") for i in parsed.found}
    assert "I agree" in texts
    assert "Pick one" in texts
    assert not any(ADDRESS in t for t in texts)
    assert parsed.fields_inside == 0  # the checkbox's input is outside its unmasked words


def test_form_labels_stay_masked_in_strict_and_outside_a_page():
    assert "data-clarity-unmask" not in _render_form(unmask=False)
    # Outside any request (a worker rendering a form) nothing is unmasked.
    body = Template("{{ form }}").render(Context({"form": _Form()}))
    assert "data-clarity-unmask" not in body


def test_the_unmask_tag_is_empty_without_the_page_flag(rf):
    request = rf.get("/")
    out = Template("{% load portal %}<b{% clarity_unmask %}>x</b>").render(
        Context({"request": request})
    )
    assert out == "<b>x</b>"
    clarity.mark_unmask(request)
    out = Template("{% load portal %}<b{% clarity_unmask %}>x</b>").render(
        Context({"request": request})
    )
    assert out == f"<b {UNMASK}>x</b>"


def test_the_help_page_describes_the_wording_mode(client, people):
    _set(masking=clarity.WORDING)
    client.force_login(people["owner"])
    page = html.unescape(client.get(reverse("help")).content.decode())
    assert "only the portal's own menus, labels and headings are shown" in page
    _set(masking=clarity.STRICT)
    page = html.unescape(client.get(reverse("help")).content.decode())
    assert "Everything you read or type is masked" in page


def test_the_setup_guide_step_names_the_masking_choice(client):
    client.force_login(make_member(board=True, lots=[LotFactory()]))
    page = html.unescape(client.get(reverse("setup_step", args=["site_use"])).content.decode())
    assert "Show the portal's own wording" in page
    assert reverse("clarity_settings") in page


# --- 0.79.0 review fixes ------------------------------------------------------------------


class _BoundLabelForm(forms.Form):
    note = forms.CharField(label="Your note")


def test_a_label_set_on_the_bound_field_stays_masked():
    """R-1: a view that sets the shown label on the bound field (not the
    field) to record text gets no unmask."""
    with _cache_scope():
        request_cache.pin(clarity.UNMASK_FLAG, True)
        form = _BoundLabelForm()
        form["note"].label = f"Note for {ADDRESS}"
        body = Template("{{ form }}").render(Context({"form": form}))
    _assert_safe('<body data-clarity-mask="True">' + body + "</body>", ADDRESS)
    with _cache_scope():
        request_cache.pin(clarity.UNMASK_FLAG, True)
        body = Template("{{ form }}").render(Context({"form": _BoundLabelForm()}))
    assert "data-clarity-unmask" in body  # the class's own label is still shown


def test_a_write_during_the_page_keeps_the_wording_flag_and_reading_never_stores_false():
    """R-2: reading the flag before it is set stores nothing, and a model
    save (which drops the request cache) keeps it."""
    with _cache_scope():
        assert clarity.unmask_on() is False
        request_cache.pin(clarity.UNMASK_FLAG, True)
        assert clarity.unmask_on() is True
        request_cache.forget_all()
        request_cache.forget("")
        assert clarity.unmask_on() is True
    with _cache_scope():
        assert clarity.unmask_on() is False  # never carried into the next request
