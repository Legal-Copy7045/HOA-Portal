"""Compare portals (D-COMPARE, owner 2026-12-22): what the settings file may
hold, who may save and compare, hostile files, what counts as a difference and
which differences are expected. Fictional data only."""

from __future__ import annotations

import json
import re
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


@pytest.fixture
def mail_aside(monkeypatch):
    """Email reaches real people on a test run's portal: not what is tested."""
    monkeypatch.delitem(sc.WRONG_ON_TEST, ("server", "mail_goes_to"))


def _saved(user) -> dict:
    return json.loads(sc.snapshot(actor=user))


def _compare(user, data, live=""):
    credentials.forget()
    return sc.compare(actor=user, raw=json.dumps(data).encode(), live=live)


def _section(result, key):
    return next(s for s in result.sections if s.section.key == key)


def _labels(rows):
    return [d.label for d in rows]


def _pair(*values):
    return [{"label": "x", "raw": v, "shown": v} for v in values]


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
        ("stripe", "STRIPE_SECRET_KEY", "rk" + "_live_FICTIONAL0", "live"),
        ("stripe", "STRIPE_SECRET_KEY", "rk" + "_test_FICTIONAL0", "test"),
        ("stripe", "STRIPE_SECRET_KEY", "something else", ""),
        ("postgrid", "POSTGRID_API_KEY", "live" + "_sk_FICTIONAL0", "live"),
        ("postgrid", "POSTGRID_API_KEY", "test" + "_sk_FICTIONAL0", "test"),
        ("twilio_verify", "SMS_AUTH_TOKEN", "FICTIONAL0", ""),
    ],
    # The IDs file may hold nothing shaped like a key.
    ids=["stripe-live", "stripe-test", "stripe-other", "postgrid-live", "postgrid-test", "twilio"],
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
    left_out = {s.section.key for s in result.not_compared}
    assert {s.section.key for s in result.sections} - left_out == mine
    assert left_out == {s.key for s in sc.SECTIONS} - mine  # named, with no setting shown
    assert not any(s.look or s.expected or s.same for s in result.not_compared)
    # One the file lacks is said to be left out, never counted as the same.
    result = _compare(officer, _saved(board))
    assert {"server", "backups", "jobs"} == {s.section.key for s in result.not_compared}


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
    [
        (s, k, live, test)
        for (s, k), (live, tests, _why) in sc.ONE_WAY.items()
        for test in ([tests] if isinstance(tests, str) else tests)
    ],
)
def test_a_one_way_difference_is_expected_only_that_way_round(section, key, on_live, on_test):
    live, test = _pair(on_live, on_test)
    assert sc.why_expected(section, key, live, test, sc.HERE)
    assert sc.why_expected(section, key, test, live, sc.THERE)
    assert not sc.why_expected(section, key, test, live, sc.HERE)
    assert not sc.why_expected(section, key, live, test, sc.THERE)
    assert not sc.why_expected(section, key, live, test, "")


def test_what_differs_by_design_is_expected(officer, mail_aside, monkeypatch):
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


def test_a_newer_release_on_the_live_portal_needs_a_look(officer, mail_aside, settings):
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


# --- The same on both, and still wrong --------------------------------------------------------


@pytest.mark.parametrize(
    ("section", "key", "value"),
    [
        (s, k, v)
        for (s, k), (wrong, _why) in sc.WRONG_ON_TEST.items()
        for v in ([wrong] if isinstance(wrong, str) else wrong)
    ],
)
def test_real_money_or_mail_on_the_test_portal_is_wrong_whatever_live_has(section, key, value):
    live, test = _pair(value, value)
    assert sc.what_is_wrong(section, key, live, test, sc.HERE)
    assert sc.what_is_wrong(section, key, live, test, sc.THERE)
    assert sc.what_is_wrong(section, key, None, test, sc.HERE)  # only the test side has it
    assert not sc.what_is_wrong(section, key, live, None, sc.HERE)
    assert not sc.what_is_wrong(section, key, live, test, "")


@pytest.mark.parametrize("value", [sc.TESTERS, sc.ONE_ADDRESS])
def test_a_live_portal_whose_email_reaches_nobody_real_is_wrong(value):
    a, b = _pair(value, value)
    assert "does not reach" in sc.what_is_wrong("server", "mail_goes_to", a, b, sc.HERE)
    ok, limited = _pair(sc.EVERYONE, value)
    assert not sc.what_is_wrong("server", "mail_goes_to", ok, limited, sc.HERE)


def test_the_same_live_setting_on_both_is_listed_with_the_reason(officer, monkeypatch, client):
    from payments import providers

    monkeypatch.setattr(providers, "live_allowed", lambda: True)
    data = _saved(officer)
    assert _section(_compare(officer, data), "services").look == []  # which is live isn't known
    [row] = _section(_compare(officer, data, sc.HERE), "services").look
    assert (row.here, row.there, row.why) == ("Allowed", "Allowed", sc.TEST_CAN_CHARGE)
    client.force_login(officer)
    assert sc.TEST_CAN_CHARGE in _upload(client, json.dumps(data), live="here").content.decode()


def test_where_email_goes(settings, monkeypatch):
    from comms import testmail
    from core import environment

    settings.EMAIL_REDIRECT_ALL_TO = ""
    monkeypatch.setattr(testmail, "active", lambda: False)
    assert sc._mail_goes_to() == sc.EVERYONE
    monkeypatch.setattr(testmail, "active", lambda: True)
    assert sc._mail_goes_to() == sc.TESTERS
    monkeypatch.setattr(environment, "is_test", lambda: True)  # no test inbox set: no error
    assert sc._mail_goes_to() == sc.ONE_ADDRESS


# --- The chart of accounts ----------------------------------------------------------------


def _accounts(*rows):
    out = {}
    for number, name, parent in rows:
        out[f"account.{number}"] = {"label": f"Account {number}", "raw": name, "shown": name}
        out[f"account.{number}.parent"] = {
            "label": f"Account {number}: sits under",
            "raw": parent,
            "shown": parent or "Top",
        }
    return out


def _books(officer, monkeypatch, here, there):
    data = _saved(officer)
    data["sections"]["books"] = there
    real = sc._here

    def mine(actor, salt):
        about, problems = real(actor, salt)
        about["sections"]["books"] = here
        return about, problems

    monkeypatch.setattr(sc, "_here", mine)
    section = _section(_compare(officer, data), "books")
    return [(d.label, d.here, d.there) for d in section.look]


def test_an_account_on_one_side_only_or_with_another_name_is_shown(officer, monkeypatch):
    here = _accounts(("5000", "Expenses", ""), ("5010", "Mowing", "5000"), ("5020", "Snow", "5000"))
    there = _accounts(("5000", "Expenses", ""), ("5010", "Lawn care", "5000"))
    assert _books(officer, monkeypatch, here, there) == [
        ("Account 5010", "Mowing", "Lawn care"),
        ("Account 5020", "Snow", "Not there"),
    ]


def test_an_account_under_another_number_is_matched_by_its_name(officer, monkeypatch):
    """One row for the heading, and none for the account that sits under it."""
    here = _accounts(("5000", "Upkeep", ""), ("5010", "Mowing", "5000"))
    there = _accounts(("6000", "upkeep", ""), ("5010", "Mowing", "6000"))
    assert _books(officer, monkeypatch, here, there) == [
        ("Account Upkeep: number", "5000", "6000"),
        ("Account 5000", "Upkeep", "upkeep"),
    ]


def _config(number, *, banks=("Main", "Savings"), exempt=True, rule_bank="Main"):
    """The books as Export configuration gives them, with one account's number."""
    return {
        "accounts": [
            {
                "number": number,
                "name": "Upkeep",
                "kind": "expense",
                "fund": "",
                "parent": "",
                "active": True,
                "expense_line": True,
            }
        ],
        "account_mapping": {"upkeep": number},
        "categories": [
            {
                "key": "mowing",
                "name": "Mowing",
                "account": number,
                "kind": "expense",
                "fund": "operating",
                "exempt_function": exempt,
                "active": True,
            }
        ],
        "bank_accounts": [
            {
                "name": name,
                "fund": "operating",
                "account": number,
                "primary": False,
                "institution": "Fictional Bank",
                "last_four": "",
            }
            for name in banks
        ],
        "coding_rules": [
            {"name": "Mowing", "bank_account": banks.index(rule_bank), "category": "mowing"}
        ],
    }


def _read_books(monkeypatch, books):
    from ledger import services as ledger

    monkeypatch.setattr(ledger, "books_config", lambda: books)
    return _read("books")


def test_what_uses_a_renumbered_account_is_not_a_difference(officer, monkeypatch):
    """Its categories, bank accounts and coding rules, the banks added in another order."""
    here = _read_books(monkeypatch, _config("5100"))
    there = _read_books(monkeypatch, _config("5150", banks=("Savings", "Main")))
    here["account.5900"] = {"label": "Old", "raw": "merged:5100", "shown": "Old"}
    there["account.5900"] = {"label": "Old", "raw": "merged:5150", "shown": "Old"}
    assert _books(officer, monkeypatch, here, there) == [("Account Upkeep: number", "5100", "5150")]


def test_two_bank_accounts_of_one_name_and_the_tax_mark_are_compared(officer, monkeypatch):
    here = _read_books(monkeypatch, _config("5100", banks=("Main", "Main")))
    there = _read_books(monkeypatch, _config("5100", exempt=False))
    del there["bank.savings"]
    assert "bank.main #2" in here
    rows = _books(officer, monkeypatch, here, there)
    assert ("Category Mowing: exempt function", "Yes", "No") in rows
    assert "Bank account Main (#2 of this name)" in [r[0] for r in rows]


def test_a_chart_that_cannot_be_read_says_where_to_look(monkeypatch):
    from ledger import services as ledger
    from ledger.books_config import BooksConfigError

    def broken():
        raise BooksConfigError("Give each one a number, then export again.")

    monkeypatch.setattr(ledger, "books_config", broken)
    with pytest.raises(sc.CompareError, match="Export configuration says what to put right"):
        _read("books")


def test_a_bare_section_number_is_compared_as_it_is():
    words = sc._Words("0" * 32)
    assert sc._citation(words, "Citation", "8.4")["raw"] == "8.4"
    assert sc._citation(words, "Citation", "Bylaws 8.4")["raw"].startswith("w:")
    assert sc._citation(words, "Citation", None)["shown"] == "Blank"


def test_a_missing_citation_is_listed_beside_another_value():
    a, b = sc._item("Rule", "1"), sc._item("Rule", "2")
    note = sc._item("Rule (citation)", "w:x")
    mine, theirs = {"k": a, "k.citation": note, "k.mode": note}, {"k": b}
    assert not sc._told_by_its_item("k.citation", mine, theirs)
    assert sc._told_by_its_item("k.mode", mine, theirs)
    assert sc._told_by_its_item("k.citation", mine, {})


def test_two_accounts_of_one_name_are_never_guessed_at(officer, monkeypatch):
    here = _accounts(("5010", "Repairs", ""))
    there = _accounts(("6010", "Repairs", ""), ("6020", "Repairs", ""))
    assert [r[0] for r in _books(officer, monkeypatch, here, there)] == [
        "Account 5010",
        "Account 6010",
        "Account 6020",
    ]


def test_an_account_merged_on_one_portal_says_so(officer):
    from ledger import chart
    from ledger.models_chart import ChartAccount

    chart.sync()
    expense = next(
        a.kind for a in ChartAccount.objects.filter(number__startswith="5", merged_into=None)
    )
    target = ChartAccount.objects.create(number="5981", name="Tree care", kind=expense)
    source = ChartAccount.objects.create(number="5982", name="Shrub care", kind=expense)
    data = _saved(officer)
    assert data["sections"]["books"]["account.5982"]["shown"] == "Shrub care"
    chart.merge(source, target, actor=officer)
    rows = _section(_compare(officer, data), "books").look
    assert [(d.label, d.here, d.there) for d in rows] == [
        ("Account 5982", "Shrub care, merged into 5981 Tree care", "Shrub care")
    ]


# --- What is really in effect --------------------------------------------------------------


def _read(section):
    return sc.BY_KEY[section].collect(sc._Words("0" * 32))


def test_the_monthly_assessment_is_the_dues_schedules(monkeypatch):
    from ledger import services as ledger

    monkeypatch.setattr(ledger, "monthly_assessment_cents", lambda month: 5200)
    row = _read("rules")["dues.monthly_cents"]
    assert row["raw"] == "5200" and "52" in row["shown"]


def test_a_location_or_a_list_of_homes_is_never_readable(officer):
    services.set_rule(key="weather.location", value="40.70, -79.80", citation="", actor=officer)
    services.set_rule(key="tax.nonresidential_lots", value="12 40", citation="", actor=officer)
    found = _read("rules")
    for key in ("weather.location", "tax.nonresidential_lots"):
        assert (found[key]["raw"], found[key]["shown"]) == ("1", "Filled in")


@pytest.mark.parametrize(
    "number", ["123456", "+1 (555) 010-0123", "12, 40"], ids=["mailer-id", "phone", "lots"]
)
def test_a_text_of_digits_only_is_never_a_mark_that_could_be_tried(number):
    item = sc._Words("0" * 32)("Mailer ID", number)
    assert item["raw"] == "1" and item["shown"] == "Filled in"
    assert sc._Words("0" * 32)("Notes", f"Suite {number}")["raw"].startswith("w:")


def test_a_limit_the_board_cleared_is_not_its_default(officer):
    from payments import costs

    key = costs.cap_key(costs.BANK)
    before = _read("rules")[key]
    services.set_rule(key=key, value="", citation="", actor=officer)
    after = _read("rules")[key]
    assert after["shown"] == "No limit" and after["raw"] != before["raw"]


def test_a_removed_picture_reads_none(officer):
    from community.models import BrandLogo, LoginBackground

    BrandLogo.objects.create(file="branding/a.png", uploaded_by=officer)
    LoginBackground.objects.create(variant="phone", file="branding/b.jpg", uploaded_by=officer)
    found = _read("community")
    assert found["logo"]["shown"] == found["login_picture.phone"]["shown"] == "Set"
    assert found["login_picture.desktop"]["shown"] == "None"
    BrandLogo.objects.create(uploaded_by=officer)
    LoginBackground.objects.create(variant="phone", uploaded_by=officer)
    found = _read("community")
    assert found["logo"]["shown"] == found["login_picture.phone"]["shown"] == "None"


def test_an_unedited_letter_is_the_portals_own_wording(officer):
    from community import welcome_letter
    from ledger.models import LetterKind

    found = _read("wording")
    for key in (*(f"letter.{k}" for k in LetterKind.values), "welcome.owner", "welcome.household"):
        assert found[key]["shown"].startswith("Text, "), key
    subject, body, _row = welcome_letter.current(welcome_letter.HOUSEHOLD)
    welcome_letter.save(
        subject=subject, body=f"{body}\n\nMore.", actor=officer, kind=welcome_letter.HOUSEHOLD
    )
    after = _read("wording")
    assert [k for k in found if found[k]["raw"] != after[k]["raw"]] == ["welcome.household"]


def test_two_areas_of_one_name_are_both_compared_with_their_fees():
    from community.models import CommonArea, CommonAreaKind, ReservationSettings

    kind = CommonAreaKind.values[0]
    CommonArea.objects.create(name="Pavilion", kind=kind, active=False)
    area = CommonArea.objects.create(name="Pavilion", kind=kind, notes=NAMED)
    ReservationSettings.objects.create(area=area, deposit_cents=10_000)
    found = _read("places")
    assert found["area.pavilion"]["shown"] == "Not in use"
    assert found["area.pavilion #2"]["shown"] == "In use"
    assert found["area.pavilion #2.deposit_cents"]["shown"] == "$100.00"
    assert found["area.pavilion #2.fee_cents"]["shown"] == "None"
    assert found["area.pavilion #2.notes"]["raw"].startswith("w:")


def test_a_list_counts_and_still_tells_other_contents_apart():
    words = sc._Words("0" * 32)
    one = sc._listed(words, "Rules", [["Maple", 1], ["Birch", 2]], "rule", "rules")
    same = sc._listed(words, "Rules", [["Birch", 2], ["Maple", 1]], "rule", "rules")
    other = sc._listed(words, "Rules", [["Birch", 2], ["Cedar", 1]], "rule", "rules")
    assert one == same and one["shown"] == other["shown"] == "2 rules"
    assert one["raw"] != other["raw"]
    assert sc._listed(words, "Rules", [["Maple", 1]], "rule", "rules")["shown"] == "1 rule"


def test_an_amount_held_or_an_account_number_is_only_filled_in_or_blank(officer):
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    profile.resale_reserves_cents = 1_234_567
    profile.resale_insurance_company = "Fictional Mutual"
    profile.save()
    found = _read("community")
    assert found["resale_reserves_cents"]["raw"] == "1"
    assert found["resale_reserves_cents"]["shown"] == "Filled in"
    assert found["resale_insurance_cents"]["shown"] == "Blank"
    assert found["resale_insurance_company"]["raw"].startswith("w:")
    assert sc._filled("Last four digits", "4321")["raw"] == "1"
    assert "4321" not in str(sc._filled("Last four digits", "4321"))


# Fields of the models read field by field that are left out on purpose: who and
# when, and links to this portal's own records. A new field must be compared,
# or named here.
WHO_AND_WHEN = {
    "id",
    "created_by",
    "created_at",
    "changed_by",
    "changed_at",
    "updated_by",
    "updated_at",
    "archived_by",
    "archived_at",
    "saved_by",
    "saved_at",
}


@pytest.mark.parametrize(
    ("model", "section", "left_out"),
    [
        ("community.CommonArea", "places", set()),
        ("community.ReservationSettings", "places", set()),
        ("arc.ArcProjectType", "arc", {"former_names"}),  # for its own older requests
        ("comms.InboxTopicAddress", "inbox", {"last_seen_at"}),
        ("comms.InboxTag", "inbox", set()),
        ("comms.InboxFilingRule", "inbox", {"item_id"}),
        ("comms.InboxSavedReply", "inbox", {"title_key"}),
        ("community.GuideEntry", "wording", {"checked_on", "check_months"}),
        ("community.CommunityProfile", "community", None),
    ],
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_every_field_of_a_setting_is_compared_or_left_out_on_purpose(model, section, left_out):
    import inspect
    import re

    from django.apps import apps

    names = {f.name for f in apps.get_model(model)._meta.concrete_fields} - WHO_AND_WHEN
    if left_out is None:
        assert names - set(_read(section)) == PROFILE_LEFT_OUT
        return
    read = set(re.findall(r"[a-z_]+", inspect.getsource(sc.BY_KEY[section].collect)))
    assert names - read == left_out


PROFILE_LEFT_OUT = set()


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
        "the first day there is": {"made": "0001-01-01T00:00Z"},
        "a bad version": {"version": "1.0"},
        "half a character in the address": {"address": "\ud800"},
        "half a character in a setting": {"sections": {"x": {"a": {**item, "label": "\ud800"}}}},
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


def test_a_portal_with_no_known_release_still_compares(officer, mail_aside, settings, good_file):
    assert sc._version("unknown") == sc._version("abc") == sc._version("1.2.x") == ()
    assert sc.read_file(json.dumps({**good_file, "version": "unknown"}).encode())
    data = _saved(officer)
    _change(data, "server", "version", "abc")  # an edited file
    settings.APP_RELEASE = "unknown"
    result = _compare(officer, data, sc.HERE)
    assert _labels(_section(result, "server").look) == ["Release"]


def test_the_longest_chart_of_accounts_fits_the_file():
    from ledger import books_config

    b = books_config
    most = 5 * b.MAX_ACCOUNTS + 4 * b.MAX_CATEGORIES + 4 * b.MAX_BANK_ACCOUNTS
    assert most < sc.MAX_ITEMS


# --- The page -------------------------------------------------------------------------------


def _upload(client, text, **data):
    file = SimpleUploadedFile("other.portal-settings.txt", text.encode(), "text/plain")
    return client.post(reverse("config_compare"), {"step": "compare", "file": file, **data})


def test_saving_and_comparing_through_the_page_changes_nothing_but_the_audit(
    client, officer, mail_aside
):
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


def test_a_section_that_cannot_be_read_is_said_before_saving(client, officer, monkeypatch):
    """#565: only the other portal's page said it was missing."""

    def broken(_words):
        raise sc.CompareError("The accounts file has a mistake in it.")

    from dataclasses import replace

    page = reverse("config_compare")
    client.force_login(officer)
    assert "compare-not-in-file" not in client.get(page).content.decode()
    monkeypatch.setattr(
        sc, "SECTIONS", [replace(s, collect=broken) if s.key == "books" else s for s in sc.SECTIONS]
    )
    shown = client.get(page).content.decode()
    assert shown.count("compare-not-in-file") == 1
    assert "The accounts file has a mistake in it." in shown
    assert "books" not in _saved(officer)["sections"]


# --- Leftovers of 0.175.0 (D-SWEEP-0179-3) --------------------------------------------------


def test_two_project_types_that_differ_only_in_capitals_are_both_kept(officer):
    from arc.models import ArcProjectType

    for name, active in (("Trellis", True), ("trellis", False)):
        ArcProjectType.objects.create(name=name, active=active)
    pattern = re.compile(r"type\.trellis( #2)?")
    types = {k: v["shown"] for k, v in _read("arc").items() if pattern.fullmatch(k)}
    assert sorted(types) == ["type.trellis", "type.trellis #2"]
    assert sorted(types.values()) == ["In use", "Not in use"]


def test_the_approval_wording_never_edited_is_the_standard_one(officer):
    from arc import approval_notice

    mine = _read("wording")["arc_approval"]
    assert mine == sc._Words("0" * 32)("ARC approval wording", approval_notice.current_text())
    assert mine["shown"] != "Blank"


def test_reading_the_books_adds_no_account(officer):
    from ledger.models_chart import ChartAccount

    ChartAccount.objects.all().delete()
    assert any(k.startswith("account.") for k in _read("books"))
    assert not ChartAccount.objects.exists()


def test_an_account_number_with_a_dot_is_one_account(officer, monkeypatch):
    here = _accounts(("6000", "Upkeep", ""), ("6000.1", "Mowing", "6000"))
    there = _accounts(("6000", "Upkeep", ""), ("6000.2", "Mowing", "6000"))
    assert _books(officer, monkeypatch, here, there) == [
        ("Account Mowing: number", "6000.1", "6000.2")
    ]
    there = _accounts(("6000", "Upkeep", ""))
    assert _books(officer, monkeypatch, here, there) == [("Account 6000.1", "Mowing", "Not there")]


def test_a_detail_that_names_a_renumbered_account_is_the_same(officer, monkeypatch):
    def side(number):
        out = _accounts((number, "Mowing", ""))
        for key in ("category.lawn.account", "bank.main.st.account", "mapping.lawn"):
            out[key] = {"label": key, "raw": number, "shown": number}
        return out

    assert _books(officer, monkeypatch, side("6000"), side("6100")) == [
        ("Account Mowing: number", "6000", "6100")
    ]


def test_a_file_without_the_services_still_shows_what_is_wrong_here(officer, monkeypatch):
    """The board saves a file with no Services: a test portal that may take real
    payments is wrong whatever the other side holds."""
    from payments import providers

    monkeypatch.setattr(providers, "live_allowed", lambda: True)
    data = _saved(officer)
    del data["sections"]["services"]
    section = _section(_compare(officer, data, sc.THERE), "services")
    assert section.problem and section.same == 0
    [row] = section.look
    assert (row.here, row.there, row.why) == ("Allowed", "Not known", sc.TEST_CAN_CHARGE)
    assert _section(_compare(officer, data, sc.HERE), "services").look == []


def test_a_file_too_large_to_be_read_back_is_never_saved(officer, client, monkeypatch):
    monkeypatch.setattr(sc, "MAX_ITEMS", 5)
    before = AuditEvent.objects.filter(action="config.settings_saved").count()
    with pytest.raises(sc.CompareError, match="larger than a settings file can hold"):
        _saved(officer)
    client.force_login(officer)
    page = client.post(reverse("config_compare"), {"step": "save"}, follow=True)
    assert "Nothing was saved" in page.content.decode()
    assert AuditEvent.objects.filter(action="config.settings_saved").count() == before
