"""Compare portals (D-COMPARE, owner 2026-12-22): what the settings file may
hold, who may save and compare, hostile files, what counts as a difference and
which differences are expected. Fictional data only."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from audit.models import AuditEvent
from community import config_transfer, services
from community import settings_compare as sc
from community.models import Role
from community.tests.factories import LotFactory, make_member
from community.tests.test_config_transfer import SENDER, SMTP2GO_KEY, _configure
from core import credentials, features, keep_config

pytestmark = pytest.mark.django_db

NAMED = "Ask for Quillon Testperson at the gate"  # fictional; free text can name a person


@pytest.fixture
def officer():
    from core import setup_mode

    user = make_member(board=True, roles=[Role.SYSADMIN])
    setup_mode.start(reason="fresh install")
    return user


def _saved(user) -> dict:
    return json.loads(sc.snapshot(actor=user))


def _compare(user, data, live=""):
    credentials.forget()
    return sc.compare(actor=user, raw=json.dumps(data).encode(), live=live)


def _section(result, key):
    return next(s for s in result.sections if s.section.key == key)


def _labels(rows):
    return [d.label for d in rows]


def _change(data, section, key, raw, shown=None):
    data["sections"][section][key].update(raw=raw, shown=shown or raw)


# --- What the file holds --------------------------------------------------------------------


def test_the_file_never_holds_a_key_a_person_or_the_words_of_free_text(officer):
    _configure(officer)
    lot = LotFactory(street_address="77 Fictional Compare Lane")
    owner = make_member(lots=[lot], email="compare.owner@example.com")
    services.update_letter_settings(
        actor=officer, request=None, letterhead=NAMED, remit_to="PO Box 9, Testville"
    )
    text = sc.snapshot(actor=officer)
    data = json.loads(text)
    for never in (
        SMTP2GO_KEY,
        SMTP2GO_KEY[-4:],
        SENDER,
        NAMED,
        "PO Box 9",
        "Please pay",
        "Declaration 8.1",
        "77 Fictional Compare Lane",
        owner.email,
        owner.person.display_name,
        officer.email,
        officer.person.display_name,
    ):
        assert never not in text, never
    assert data["sections"]["services"]["smtp2go"]["shown"] == "Set"
    assert set(data["sections"]) == {s.key for s in sc.SECTIONS}


def test_a_secret_field_is_only_ever_set_or_missing(officer):
    _configure(officer)
    found = _saved(officer)["sections"]["services"]
    secret = {f"{s.key}.{f.name}" for s in credentials.SERVICES for f in s.fields if f.secret}
    assert secret and not secret & set(found)


@pytest.mark.parametrize(
    ("service", "name", "value", "mode"),
    [
        ("stripe", "STRIPE_SECRET_KEY", "rk_live_FICTIONAL0", "live"),
        ("stripe", "STRIPE_SECRET_KEY", "rk_test_FICTIONAL0", "test"),
        ("stripe", "STRIPE_SECRET_KEY", "something else", ""),
        ("postgrid", "POSTGRID_API_KEY", "live_sk_FICTIONAL0", "live"),
        ("postgrid", "POSTGRID_API_KEY", "test_sk_FICTIONAL0", "test"),
        ("twilio_verify", "SMS_AUTH_TOKEN", "FICTIONAL0", ""),
    ],
)
def test_test_or_live_is_told_from_the_key_without_showing_it(service, name, value, mode):
    with credentials.candidate({name: value}):
        assert sc._key_mode(service) == mode


def test_the_same_words_get_another_mark_in_every_file(officer):
    services.update_letter_settings(actor=officer, request=None, letterhead=NAMED)
    first, second = _saved(officer), _saved(officer)
    marks = [d["sections"]["community"]["letterhead"]["raw"] for d in (first, second)]
    assert marks[0].startswith("w:") and marks[0] != marks[1]


def test_every_kept_setting_is_compared_or_says_why_not():
    """A new kind of setting forces a decision here."""
    kept = {label for label, _group in keep_config.CONFIG_MODELS}
    assert kept == set(sc.COVERED) | set(sc.NOT_COMPARED)
    assert not set(sc.COVERED) & set(sc.NOT_COMPARED)
    assert set(sc.COVERED.values()) <= set(sc.BY_KEY)


# --- Who may --------------------------------------------------------------------------------


@pytest.mark.parametrize("roles", [[Role.AUDITOR], [Role.ARC_REVIEWER], []])
def test_only_the_board_or_the_sysadmin_may_save_or_compare(client, officer, roles):
    data = sc.snapshot(actor=officer).encode()
    other = make_member(lots=[LotFactory()], roles=roles)
    with pytest.raises(PermissionDenied):
        sc.snapshot(actor=other)
    with pytest.raises(PermissionDenied):
        sc.compare(actor=other, raw=data)
    client.force_login(other)
    assert client.get(reverse("config_compare")).status_code == 403
    assert client.post(reverse("config_compare"), {"step": "save"}).status_code == 403


def test_each_section_needs_the_permission_its_own_page_needs(officer):
    sysadmin = make_member(roles=[Role.SYSADMIN])
    board = make_member(board=True)
    mine, theirs = set(_saved(sysadmin)["sections"]), set(_saved(board)["sections"])
    assert "server" in mine and not mine & {"books", "inbox", "board_permissions", "places"}
    assert "books" in theirs and not theirs & {"server", "backups"}
    # A section the comparer may not see is not shown, though the file has it.
    result = _compare(sysadmin, _saved(officer))
    assert {s.section.key for s in result.sections} == mine
    # One the file lacks is said to be left out, never counted as the same.
    result = _compare(officer, _saved(board))
    assert {"server", "backups"} == {s.section.key for s in result.not_compared}


# --- Differences ----------------------------------------------------------------------------


def test_a_portal_compared_with_itself_has_no_difference(officer):
    _configure(officer)
    result = _compare(officer, _saved(officer))
    assert (result.look, result.expected, result.not_compared) == (0, 0, [])
    assert result.same > 300


def test_a_real_difference_shows_both_sides(officer):
    data = _saved(officer)
    key = next(f.key for f in features.FEATURES if f.key not in features.SECURITY_FEATURES)
    before = features.states()[key]
    features.set_feature(key, not before, actor=officer)
    services.set_rule(key="dues.due_day", value="7", citation="Declaration 8.1", actor=officer)
    services.update_letter_settings(actor=officer, request=None, letterhead=NAMED)
    result = _compare(officer, data)
    [feature] = _section(result, "features").look
    assert (feature.here, feature.there) == (("Off", "On") if before else ("On", "Off"))
    due = [d for d in _section(result, "rules").look if "(citation)" not in d.label]
    assert [d.here for d in due] == ["7"]
    [letterhead] = _section(result, "community").look
    assert letterhead.here.startswith("Text, ") and NAMED not in letterhead.here


def test_words_of_the_same_length_still_read_as_different(officer):
    services.update_letter_settings(actor=officer, request=None, letterhead="Maple Run")
    data = _saved(officer)
    services.update_letter_settings(actor=officer, request=None, letterhead="Birch Run")
    [row] = _section(_compare(officer, data), "community").look
    assert row.there == f"{row.here}, different words"


def test_a_key_missing_on_one_side_is_one_row(officer):
    """Its details (region, sender) are not listed again beside it."""
    data = _saved(officer)
    _configure(officer)
    rows = _section(_compare(officer, data), "services").look
    named = [d for d in rows if d.label.startswith(credentials.BY_KEY["smtp2go"].label)]
    assert [(d.here, d.there) for d in named] == [("Set", "Missing")]


@pytest.mark.parametrize(
    ("section", "key", "on_live", "on_test"),
    [(s, k, live, test) for (s, k), (live, test, _why) in sc.ONE_WAY.items()],
)
def test_a_one_way_difference_is_expected_only_that_way_round(section, key, on_live, on_test):
    live, test = ({"label": "x", "raw": v, "shown": v} for v in (on_live, on_test))
    assert sc.why_expected(section, key, live, test, sc.HERE)
    assert sc.why_expected(section, key, test, live, sc.THERE)
    assert not sc.why_expected(section, key, test, live, sc.HERE)
    assert not sc.why_expected(section, key, live, test, sc.THERE)
    assert not sc.why_expected(section, key, live, test, "")


def test_what_differs_by_design_is_expected(officer, monkeypatch):
    from core import env_appearance

    monkeypatch.setattr(env_appearance, "key", lambda: "development")
    data = _saved(officer)
    data.update(address="https://other.example.org", site="production")
    _change(data, "server", "address", "https://other.example.org")
    _change(data, "server", "scheme", "slate")
    result = _compare(officer, data)
    server = _section(result, "server")
    assert result.live == sc.THERE
    assert _labels(server.expected) == ["Address", "Site color scheme"]
    assert server.look == []


def test_a_newer_release_on_the_live_portal_needs_a_look(officer, settings):
    data = _saved(officer)
    settings.APP_RELEASE = "0.170.0"
    data["version"] = "0.171.0"
    _change(data, "server", "version", "0.171.0")
    assert _labels(_section(_compare(officer, data, sc.HERE), "server").expected) == ["Release"]
    assert _labels(_section(_compare(officer, data, sc.THERE), "server").look) == ["Release"]


def test_a_setting_only_another_release_has_is_expected(officer, settings):
    data = _saved(officer)
    data["sections"]["features"]["a_later_feature"] = {
        "label": "A later feature",
        "raw": "1",
        "shown": "On",
    }
    [row] = _section(_compare(officer, data), "features").look  # the same release: a look
    assert (row.here, row.there) == ("Not there", "On")
    settings.APP_RELEASE = "0.170.0"
    [row] = _section(_compare(officer, data), "features").expected
    assert row.why == sc.OTHER_RELEASE


def test_the_live_portal_is_worked_out_or_said(officer):
    here = {"site": "development"}
    assert sc._live_side(here, {"site": "production"}) == sc.THERE
    assert sc._live_side({"site": "production"}, {"site": "test"}) == sc.HERE
    assert sc._live_side(here, {"site": "development"}) == ""
    assert sc._live_side(here, {"site": "development"}, sc.HERE) == sc.HERE


# --- Hostile files --------------------------------------------------------------------------


def _broken():
    item = {"label": "x", "raw": "1", "shown": "1"}
    return {
        "not json": b"hello",
        "not text": b"\xff\xfe\x00",
        "a list": b"[]",
        "nested too deep": b"[" * 100_000,
        "a duplicate key": b'{"kind": "a", "kind": "b"}',
        "not a number": b'{"kind": NaN}',
        "another kind": {"kind": "other"},
        "an unknown key": {"extra": 1},
        "a bad salt": {"salt": "zz"},
        "a bad date": {"made": "2026-99-99T00:00Z"},
        "a bad version": {"version": "1.0"},
        "a bad site": {"site": "elsewhere"},
        "sections not a map": {"sections": []},
        "an item with more": {"sections": {"features": {"a": {**item, "href": "x"}}}},
        "an item not text": {"sections": {"features": {"a": {**item, "raw": 1}}}},
        "an item too long": {"sections": {"features": {"a": {**item, "shown": "x" * 9000}}}},
        "too many items": {
            "sections": {"features": {str(n): item for n in range(sc.MAX_ITEMS + 1)}}
        },
        "a newer format": {"format": sc.FORMAT + 1},
        "too large": b" " * (sc.MAX_FILE_BYTES + 1),
        "the locked file": config_transfer.MAGIC.encode() + b"\n{}\nAAAA\n",
    }


@pytest.fixture(scope="module")
def good_file():
    return {
        "kind": sc.KIND,
        "format": sc.FORMAT,
        "made": "2026-12-22T15:00Z",
        "salt": "0" * 32,
        "address": "https://other.example.org",
        "version": "0.163.0",
        "site": "production",
        "sections": {},
    }


@pytest.mark.parametrize("what", _broken())
def test_a_broken_or_hostile_file_is_refused(good_file, what):
    assert sc.read_file(json.dumps(good_file).encode())["version"] == "0.163.0"
    bad = _broken()[what]
    if isinstance(bad, dict):
        bad = json.dumps({**deepcopy(good_file), **bad}).encode()
    with pytest.raises(sc.CompareError) as refused:
        sc.read_file(bad)
    if what == "the locked file":
        assert str(refused.value) == sc.LOCKED_FILE


# --- The page -------------------------------------------------------------------------------


def _upload(client, text, **data):
    file = SimpleUploadedFile("other.portal-settings.txt", text.encode(), "text/plain")
    return client.post(reverse("config_compare"), {"step": "compare", "file": file, **data})


def test_saving_and_comparing_through_the_page_changes_nothing_but_the_audit(client, officer):
    client.force_login(officer)
    assert client.get(reverse("config_compare")).status_code == 200
    saved = client.post(reverse("config_compare"), {"step": "save"})
    assert "attachment" in saved["Content-Disposition"] and saved["Cache-Control"] == "no-store"
    data = json.loads(saved.content)
    data["sections"]["features"]["x"] = {
        "label": "<script>alert(1)</script>",
        "raw": "1",
        "shown": "<b>On</b>",
    }
    before = _saved(officer)["sections"]
    page = _upload(client, json.dumps(data), live="here")
    html = page.content.decode()
    assert page.status_code == 200 and 'data-testid="compare-look-features"' in html
    assert "<script>alert(1)" not in html and "&lt;b&gt;On&lt;/b&gt;" in html
    after = _saved(officer)["sections"]
    assert {k: set(v) for k, v in before.items()} == {k: set(v) for k, v in after.items()}
    events = AuditEvent.objects.filter(action__startswith="config.")
    assert {e.action for e in events} == {"config.settings_saved", "config.compared"}
    done = events.get(action="config.compared").metadata
    assert done["look"] == 1 and set(done) == {"look", "expected", "same"}


def test_a_wrong_file_is_explained_on_the_page(client, officer):
    client.force_login(officer)
    page = _upload(client, "hello")
    assert page.status_code == 200 and sc.WRONG_FILE in page.content.decode()
    assert "compare-result" not in page.content.decode()


def test_the_board_finds_it_in_settings_and_the_sysadmin_on_keys(client):
    client.force_login(make_member(board=True))
    assert reverse("config_compare") in client.get(reverse("settings_hub")).content.decode()
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    assert reverse("config_compare") in client.get(reverse("keys_connections")).content.decode()
