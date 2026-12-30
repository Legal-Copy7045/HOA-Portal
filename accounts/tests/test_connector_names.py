"""Owners' names and home addresses never reach Claude (D-CONNECTOR-NAMES): homes are lot
numbers, known names and addresses in typed text are replaced, a search never says whose
record matched, and links carry neither. All data is fictional."""

from __future__ import annotations

import json

import pytest
from django.utils import timezone

from accounts import connector_names, connector_reads, connector_tools
from accounts.connector_names import A_BOARD_MEMBER, A_FORMER_OWNER, AN_ADDRESS, AN_OWNER
from accounts.tests.test_connector_reads import _meeting, _owner_request, _violation
from community.models import ContactProfile, Person
from community.tests.factories import LotFactory, days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

BASE = "https://portal.example.test"


@pytest.fixture(autouse=True)
def site(settings):
    settings.PORTAL_BASE_URL = BASE


@pytest.fixture
def board():
    return _named(make_member(board=True), "Avery Quillfeather")


def _named(user, name, legal=""):
    with system_access("test"):
        Person.objects.filter(user=user).update(display_name=name, legal_name=legal)
    return user


@pytest.fixture
def lot():
    return LotFactory(number=117, street_address="165 Imaginary Orchard Way")


@pytest.fixture
def owner(lot):
    return _named(make_member(lots=[lot]), "Morgan Reyes", "Morgan Alexandra Reyes")


def _call(user, name, **arguments):
    """The whole path of a tool: what ``call`` would send, as text."""

    class Grant:
        scope = connector_tools.connector.SCOPE_READ

    Grant.user = user
    return connector_tools.call(Grant, name, arguments)


def mask(text):
    return connector_names.Names().mask(text)


# --- Names and addresses in typed text ----------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Morgan Reyes",
        "MORGAN REYES",
        "morgan reyes",
        "Reyes, Morgan",
        "Morgan A. Reyes",
        "Morgan Alexandra Reyes",
        "M. Reyes",
        "Mrs. Reyes",
        "Mr. and Mrs. Reyes",
        "the Reyes family",
        "Reyes",
        "Morgan",
        "Morgan\u00a0Reyes",
        "Morgan\u200b Rey\u200bes",
        "Morgan  \n Reyes",
        "Morgan_Reyes",
        "165 Imaginary Orchard Way",
        "165 imaginary orchard wy",
        "165, Imaginary Orchard",
        "165 IMAGINARY  ORCHARD WAY",
    ],
)
def test_a_known_name_or_address_becomes_the_lot_number(owner, text):
    assert mask(f"Fence next to {text}.") == "Fence next to Lot 117."


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("Morgan's fence", "Lot 117's fence"),
        ("Morgan\u2019s fence", "Lot 117\u2019s fence"),
        ("the Reyes' shed", "the Lot 117' shed"),
        ("Reyes_Morgan.pdf", "Lot 117.pdf"),
        ("165 Imaginary Orchard Way (Lot 117)", "Lot 117"),
        ("999 Imaginary Orchard Way", AN_ADDRESS),
        ("163 & 165 Imaginary Orchard Way", f"{AN_ADDRESS} and Lot 117"),
        ("the light on Imaginary Orchard Way", "the light on Imaginary Orchard Way"),
        ("Morganite and Reyesville stay", "Morganite and Reyesville stay"),
    ],
)
def test_names_and_addresses_inside_other_words_and_lists(owner, text, shown):
    assert mask(text) == shown


def test_accents_and_apostrophes_are_seen_through():
    _named(make_member(lots=[LotFactory(number=8)]), "José O\u2019Brannigan")
    for text in ("Jose O'Brannigan", "JOSÉ O\u2019BRANNIGAN", "Jose\u0301 O'Brannigan"):
        assert mask(text) == "Lot 8"


def test_every_kind_of_person_on_record_is_left_out(lot, owner):
    """A co-owner, a tenant or other contact, a former owner and an earlier name."""
    from community.models import Account, AccountContact, Ownership, PersonNameChange

    _named(make_member(lots=[lot]), "Tamsin Okonkwo")
    renter = _named(make_member(), "Dariusz Vexley")
    seller = _named(make_member(), "Philippa Zandt")
    with system_access("test"):
        AccountContact.objects.create(
            account=Account.objects.get(lot=lot, closed_on=None),
            person=renter.person,
            kind="authorized",
            start_date=days_ago(5),
        )
        Ownership.objects.create(
            person=seller.person,
            lot=LotFactory(number=9),
            ownership_type="sole",
            start_date=days_ago(900),
            end_date=days_ago(400),
        )
        PersonNameChange.objects.create(
            person=owner.person,
            old_display_name="Morgan Hollenbeck",
            new_display_name="Morgan Reyes",
            reason="Marriage",
            how="board",
        )
    assert mask("Tamsin Okonkwo and Dariusz Vexley") == "Lot 117"
    assert mask("Philippa Zandt") == A_FORMER_OWNER
    assert mask("Morgan Hollenbeck") == "Lot 117"
    assert mask("Hollenbeck") == "Lot 117"


def test_two_homes_with_the_same_last_name_give_no_lot_number(owner):
    _named(make_member(lots=[LotFactory(number=3)]), "Casey Reyes")
    assert mask("Casey Reyes") == "Lot 3"
    assert mask("Ask Reyes") == f"Ask {AN_OWNER}"


def test_an_everyday_word_that_is_also_a_name_stays_unless_the_whole_name_is_there(lot):
    _named(make_member(lots=[lot]), "Rose Young")
    assert mask("A young rose bush") == "A young rose bush"
    assert mask("Rose Young") == "Lot 117"
    assert mask("Mrs. Young called; the Young family agrees") == "Lot 117 called; Lot 117 agrees"


def test_a_household_or_a_trust_on_the_deed(lot):
    _named(make_member(lots=[lot]), "Morgan & Casey Reyes")
    _named(make_member(lots=[LotFactory(number=4)]), "The Hollenbeck Family Trust")
    _named(make_member(lots=[LotFactory(number=5)]), "Hillcrest Homes LLC")
    assert mask("Morgan Reyes") == mask("Casey Reyes") == mask("Reyes") == "Lot 117"
    assert mask("The Hollenbeck Family Trust") == "Lot 4"
    assert mask("Hollenbeck wrote") == "Lot 4 wrote"
    assert mask("Hillcrest Homes LLC") == "Lot 5"


@pytest.mark.parametrize(
    ("deed", "texts"),
    [
        ("Tamsin Okonkwo Living Trust dated January 5, 2020", ("Tamsin Okonkwo", "Mr. Okonkwo")),
        ("Casey Hollenbeck, Co-Trustee (deceased)", ("Casey Hollenbeck", "Hollenbeck")),
        ("Hollenbeck, Casey A.", ("Casey Hollenbeck", "Hollenbeck, Casey")),
        (
            "Okonkwo Family Holdings LLC",
            ("Okonkwo Family Holdings", "Okonkwo", "the Okonkwo family"),
        ),
        ("Okonkwo Family Holdings LLC", ("Okonkwo Holdings, L.L.C",)),
        ("Wei Li", ("Ms. Li", "Li")),
        ("Will James Young", ("Will James Young", "Will Young", "Young, Will")),
        ("Ma\u0142gorzata S\u00f8rensen", ("Malgorzata Sorensen", "S\u00d8RENSEN")),
        ("Dana Griffin", ("Gri\ufb03n", "DanaGriffin", "Griffins")),
        ("Ann-Marie Smith-Okonkwo", ("Okonkwo", "Smith-Okonkwo", "Ann-Marie")),
    ],
)
def test_deeds_as_they_are_worded_and_names_as_people_type_them(lot, deed, texts):
    _named(make_member(lots=[lot]), deed)
    for text in texts:
        assert mask(f"{text} fence") == "Lot 117 fence", text
    whole = mask(deed)  # what is left of the deed's wording names nobody
    assert whole.startswith("Lot 117") and mask(whole) == whole
    assert "Okonkwo" not in whole and "Hollenbeck" not in whole
    assert mask("January 5, 2020, wife with husband") == "January 5, 2020, wife with husband"


@pytest.mark.parametrize(
    "text",
    [
        "Imaginary Orchard Way 165",
        "Imaginary Orchard Way #165",
        "165 on Imaginary Orchard Way",
        "165 N. Imaginary Orchard Way",
        "165-Imaginary-Orchard-Way",
        "165: Imaginary Orchard Way",
        "165A Imaginary Orchard Way",
        "Lot 165 Imaginary Orchard Way",
    ],
)
def test_an_address_in_another_form(owner, text):
    assert mask(text) == "Lot 117"


def test_ordinary_sentences_stay_as_they_are(owner, lot):
    _named(make_member(lots=[LotFactory(number=12)]), "Amy Pool")
    _named(make_member(lots=[LotFactory(number=4)]), "Will Price")
    for text in (
        "They asked for a pool behind the house",
        "The vendor will price the job",
        "In 2026 Imaginary Orchard Way was paved",
        "Phase 2: Imaginary Orchard Way",
    ):
        assert mask(text) == text
    assert mask("A. Pool, Amy Pool and Will Price") == "Lot 12 and Lot 4"


def test_everyday_words_are_a_name_after_mr_or_in_a_file_name(lot):
    _named(make_member(lots=[LotFactory(number=12)]), "Amy Pool")
    _named(make_member(lots=[LotFactory(number=4)]), "Will Price")
    assert mask("Mr. will price called") == "Lot 4 called"
    assert mask("will_price.pdf") == "Lot 4.pdf"
    assert mask("Mrs. A Pool called") == "Lot 12 called"
    assert mask("A_Pool.pdf") == "Lot 12.pdf"


def test_a_year_or_an_item_number_before_an_address_with_its_number_behind(owner):
    assert mask("In 2026 Imaginary Orchard Way 165 was painted") == "In 2026 Lot 117 was painted"
    assert mask("Item 5: Imaginary Orchard Way 165") == "Item 5: Lot 117"


def test_a_street_named_just_before_a_home_hides_nothing(owner):
    for between in (", ", " - ", "\n", ": "):
        text = f"Imaginary Orchard Way{between}165 Imaginary Orchard Way"
        assert mask(text) == f"Imaginary Orchard Way{between}Lot 117", text
    # The number behind its own street stays with it, whatever street comes next.
    LotFactory(number=5, street_address="3 Elm Lane")
    LotFactory(number=6, street_address="165 Elm Lane")
    for text, expected in (
        ("Elm Lane 3, Imaginary Orchard Way 165", "Lot 5, Lot 117"),
        ("Imaginary Orchard Way 165\nElm Lane 3", "Lot 117\nLot 5"),
        ("Imaginary Orchard Way 165: Elm Lane tree removal", "Lot 117: Elm Lane tree removal"),
        ("From Elm Lane, 165 Imaginary Orchard Way", "From Elm Lane, Lot 117"),
        ("Imaginary Orchard Way 165 Elm Lane", "an address Elm Lane"),
    ):
        assert mask(text) == expected
    # A count or a house number: hidden, and no home is named for it.
    assert mask("Imaginary Orchard Way, 165 homes agreed") == "an address homes agreed"


def test_miss_as_a_verb_is_no_title(lot):
    _named(make_member(lots=[LotFactory(number=12)]), "Amy Pool")
    assert mask("Don't miss a pool day") == "Don't miss a pool day"
    assert mask("Miss A Pool called") == "Lot 12 called"
    assert mask("mrs a pool called") == "Lot 12 called"
    assert mask("mr_a_pool.pdf") == "Lot 12.pdf"


def test_names_joined_or_taken_apart():
    _named(make_member(lots=[LotFactory(number=8)]), "Jose O'Brannigan")
    _named(make_member(lots=[LotFactory(number=9)]), "Dana De Lucca")
    for text in ("OBrannigan", "Jose O Brannigan", "O&#39;Brannigan", "Jose OBrannigan"):
        assert mask(text) == "Lot 8", text
    for text in ("DeLucca", "Dana DeLucca", "Dana De Lucca", "Mrs. DeLucca"):
        assert mask(text) == "Lot 9", text


def test_file_names_dates_and_other_lots_stay_readable(owner):
    assert mask("FenceReyes2024.pdf") == "Fence_Lot 117_2024.pdf"
    assert mask("ReyesMorgan.pdf") == "Lot 117.pdf"
    assert mask("Imaginary Orchard Way 2026") == "Imaginary Orchard Way 2026"
    assert mask("Lot 14 Imaginary Orchard Way") == "Lot 14 Imaginary Orchard Way"


def test_an_owner_named_like_the_portals_own_words_changes_none(lot):
    _named(make_member(lots=[lot]), "Jan Active")
    row = {"status": "Active", "date": "Jan 12, 2027", "title": "Jan Active"}
    assert connector_names.mask_result(row) == {**row, "title": "Lot 117"}


def test_a_long_text_is_never_cut_inside_a_lot_number():
    cut = connector_reads._cut
    assert cut("The fence at Lot 12", 19) == "The fence at Lot 12"
    assert cut("The fence at Lot 123 is", 20) == "The fence at\u2026"
    assert "Lot" not in cut("The fence at Lot 123 is", 21).replace("Lot 123", "")


# Columns of names that Names doesn't read, with why.
NOT_READ = {
    ("operations.Vendor", "contact_name"): "never given: the search leaves it out",
    ("comms.InboundEmail", "sender_name"): "what a sender calls themselves, vendors too",
    ("operations.InsuranceClaim", "adjuster_name"): "an insurer's person",
    ("operations.ReimbursementClaim", "payee"): "somebody on record",
    ("operations.VolunteerTermsAcceptance", "typed_name"): "typed by somebody on record",
    ("governance.AmendmentPaperCheck", "signer_name"): "an owner on record",
    ("ledger.DisbursementLine", "payee_name"): "a vendor, or an owner on record",
    ("ledger.DisbursementCheck", "payee_name"): "a vendor, or an owner on record",
    ("ledger.ResaleRequest", "issuer_name"): "the board member who issued it, in that role",
    ("ledger.ResaleCertificateRevision", "issuer_name"): "as above",
    ("ledger.LegalEvent", "attorney"): "the association's attorney",
    ("documents.SignatureEvent", "typed_name"): "typed by somebody on record",
    ("documents.AdoptedSignature", "name_text"): "typed by somebody on record",
}


def test_every_column_of_names_is_read_or_says_why_not():
    from core import maskcopy_fields as fields

    columns = {
        (model, field)
        for value in vars(fields).values()
        if isinstance(value, dict)
        for model, kinds in value.items()
        if isinstance(kinds, dict)
        for field, kind in kinds.items()
        if kind == fields.NAME
    }
    register = {
        "community.Person",
        "community.PersonNameChange",
        "community.AccountChangeRequest",
        "arc.SignoffRequest",
    }
    left = {c for c in columns if c[0] not in register and c not in connector_names.OTHER_NAMES}
    assert left == set(NOT_READ)


def test_a_buyer_or_agent_named_in_my_items_is_left_out():
    known = connector_names.Names()
    known.add_person("Philippa Zandt", connector_names.SOMEONE, alone=False)
    known._pattern = known._build()
    assert known.mask("Resale 12 (Philippa Zandt, Lot 5)") == "Resale 12 (someone on record, Lot 5)"
    assert known.mask("Zandt") == "Zandt"  # only the whole name of somebody outside


def test_vendors_and_places_keep_their_names(owner):
    from operations.models import Vendor

    Vendor.objects.create(name="Reyes Landscaping")
    Vendor.objects.create(name="Morgan Reyes")  # an owner who is also a vendor
    assert mask("Reyes Landscaping mows for Reyes") == "Reyes Landscaping mows for Lot 117"
    assert mask("Paid Morgan Reyes") == "Paid Lot 117"


def test_a_board_member_named_in_typed_text_has_no_lot_number(board):
    assert mask("Avery Quillfeather's fence") == f"{A_BOARD_MEMBER}'s fence"


def test_a_mailing_address_elsewhere_is_left_out(owner):
    with system_access("test"):
        ContactProfile.objects.update_or_create(
            person=owner.person,
            defaults={"mail_street": "42 Lakeview Terrace", "mailing_address": "PO Box 881\nX"},
        )
    assert mask("Send it to 42 Lakeview Terrace or PO Box 881") == (
        f"Send it to {AN_ADDRESS} or {AN_ADDRESS}"
    )


def test_a_name_cut_off_at_the_end_of_a_snippet_goes_too(owner):
    clean = connector_reads._clean_snippet
    for cut in (
        "…the shed of Morgan Rey…",
        "…the shed of Morgan…",
        "…the shed at 165 Imaginary Orch…",
        "…the shed at 165…",
    ):
        shown = clean(cut)
        assert "Morgan" not in shown and "165" not in shown and "Imaginary" not in shown, shown
        assert "the shed" in shown
    assert "Orchard" not in clean("…Orchard Way is the shed…")


def test_a_very_long_text_is_cleaned_quickly(owner):
    import time

    known = connector_names.Names()
    started = time.monotonic()
    for text in ("1 & " * 20_000, "Morgan " * 10_000, "a" * 100_000, "Mr. " * 20_000):
        known.mask(text)
        known.trim_cut_end(text)
        known.trim_cut_start(text)
    assert time.monotonic() - started < 10


# --- The tools --------------------------------------------------------------------------------


def _records(lot, owner, board):
    """Something about the home in every list a tool reads, each naming its owner."""
    from arc.models import ArcRequest
    from ledger import services as ledger

    text = "Morgan Reyes of 165 Imaginary Orchard Way asked; tell Reyes."
    _violation(lot, text)
    _owner_request(lot, owner, subject=f"Zinnia bed: {text}")
    _meeting(board, title=f"Hearing for Morgan Reyes, {lot.label}")
    with system_access("test"):
        ArcRequest.objects.create(
            lot=lot,
            applicant=owner.person,
            title=f"Shed for {text}",
            description=text,
            state="in_review",
            submitted_at=timezone.now(),
        )
        ledger.post_charge(
            lot=lot,
            kind="other_charge",
            amount_cents=5000,
            description=text,
            posted_on=days_ago(70),
            actor=SYSTEM,
        )


SHOWS_THE_HOME = {
    "search",
    "arc_queue",
    "arc_request",
    "violations",
    "owner_requests",
    "meeting",
    "meetings",
    "delinquency",
    "home",
}
GIVEN = {
    "search": {"query": "zinnia"},
    "arc_request": None,
    "home": {"lot": 117},
    "meeting": None,
}


@pytest.mark.parametrize("tool", sorted(connector_tools.BY_NAME))
def test_no_tool_gives_an_owners_name_or_a_home_address(board, lot, owner, tool):
    from arc.models import ArcRequest
    from governance.models import Meeting

    _records(lot, owner, board)
    given = GIVEN.get(tool, {})
    if tool == "arc_request":
        given = {"number": ArcRequest.objects.unscoped("test").get().pk}
    if tool == "meeting":
        given = {"number": Meeting.objects.get().pk}
    if connector_tools.BY_NAME[tool].permission == "system.view_status":
        board = make_member(board=True, roles=["sysadmin"])  # the server's own logs
    answer = json.dumps(_call(board, tool, **given), ensure_ascii=False)
    for private in ("Morgan", "Reyes", "Imaginary", "165 "):
        assert private not in answer, (tool, private)
    if tool in SHOWS_THE_HOME:  # the record was there to be cleaned
        assert "Lot 117" in answer, tool


def test_a_field_a_tool_forgot_is_cleaned_all_the_same(board, lot, owner, monkeypatch):
    import dataclasses

    def leaky(user, arguments):
        return {"rows": [{"who": "Morgan Reyes", "at": [lot.label]}], "link": "/x/?q=Morgan+Reyes"}

    tool = dataclasses.replace(connector_tools.BY_NAME["my_items"], run=leaky)
    monkeypatch.setitem(connector_tools.BY_NAME, "my_items", tool)
    monkeypatch.setattr(connector_tools, "available", lambda grant: [tool])
    out = _call(board, "my_items")
    assert out == {"rows": [{"who": "Lot 117", "at": ["Lot 117"]}], "link": "/x/"}


def test_rows_about_a_home_link_to_that_home(board, lot, owner):
    _records(lot, owner, board)
    for tool, part in (
        ("violations", "/violations/"),
        ("owner_requests", "/requests/"),
        ("arc_queue", "/arc/"),
    ):
        row = _call(board, tool)["items"][0]
        assert row["home"] == "Lot 117"
        assert row["link"].startswith(BASE) and part in row["link"], row["link"]
    out = _call(board, "home", lot=117)
    assert out["link"].endswith(f"/{lot.pk}/")
    assert out["account"]["link"].endswith(f"/finance/ledger/lot/{lot.pk}/")


# --- Searching by a name ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "Morgan Reyes",
        "Reyes",
        "reye",
        "Morg",
        "yes asked",
        "es asked",
        "tell Rey",
        "165 Imaginary",
        "aginary Orchard Way as",
    ],
)
def test_a_search_never_says_whose_record_a_name_or_address_matches(board, lot, owner, query):
    from core import search as portal_search

    _records(lot, owner, board)
    out = _call(board, "search", query=query)
    # The portal's own pages and help may match; no record does, and nothing hints at one.
    own = {portal_search.AREAS[key].label for key in connector_reads.NOT_RECORDS}
    assert [r for r in out["items"] if r["area"] not in own] == []
    assert set(out["more_in"]) <= own
    assert out["query"] == query  # as asked, never the lot number it stands for
    if not out["items"]:  # known or not: the same answer
        nobody = _call(board, "search", query="Xanthippe Nobody")
        assert {**out, "query": ""} == {**nobody, "query": ""}


@pytest.mark.parametrize("query", ["mreyes", "yes@ex", "867-53"])
def test_a_search_confirms_no_email_address_or_phone_number(board, lot, owner, query):
    _violation(lot, "Write to mreyes@example.test or call 555-867-5309")
    assert _call(board, "search", query=query)["total"] == 0


def test_the_portals_own_pages_are_found_by_their_hidden_words(board):
    from core import search as portal_search

    hits = {
        r["title"]
        for g in portal_search.search(board, "smtp")
        for r in [{"title": x.title} for x in g.results]
        if g.area.key == "pages"
    }
    found = {r["title"] for r in _call(board, "search", query="smtp")["items"]}
    assert hits <= found


def test_a_search_for_a_word_still_finds_the_record(board, lot, owner):
    _records(lot, owner, board)
    rows = _call(board, "search", query="zinnia")["items"]
    assert rows and rows[0]["link"].startswith(BASE)


@pytest.mark.parametrize("query", ["Reyes", "rey", "mreyes", "example.com"])
def test_words_the_board_typed_never_confirm_a_name_or_an_email_address(board, owner, query):
    from comms.models import FaqEntry

    FaqEntry.objects.create(
        question="Who feeds the heron?",
        answer="Questions go to Morgan Reyes, mreyes@example.com",
        category="Common areas",
        updated_by=board,
    )
    assert not [
        r for r in _call(board, "search", query=query)["items"] if "heron" in r["title"].lower()
    ]
    [found] = [
        r for r in _call(board, "search", query="heron")["items"] if "heron" in r["title"].lower()
    ]
    assert "Reyes" not in str(found) and "example.com" not in str(found)


def test_a_vendors_contact_person_is_never_shown_or_confirmed(board):
    from operations.models import Vendor

    Vendor.objects.create(name="Hillcrest Mowing", contact_name="Robin", notes="Ask Robin first")
    [found] = _call(board, "search", query="Hillcrest")["items"]
    assert found["title"] == "Hillcrest Mowing" and "Robin" not in str(found)
    assert _call(board, "search", query="Robin")["items"] == []


# --- What the outside review of 0.232.0 found ---------------------------------------------


@pytest.mark.parametrize("vendor", ["Fictional Mountain Holdings", "Fictional Mountain"])
def test_a_vendors_name_never_keeps_an_owners_longer_one(board, lot, vendor):
    from operations.models import Vendor

    _named(make_member(lots=[lot]), "Fictional Mountain Holdings LLC")
    Vendor.objects.create(name=vendor)
    out = mask("Paid by Fictional Mountain Holdings LLC. Mowing by Hillcrest.")
    assert "Fictional" not in out and "Holdings" not in out and "Lot 117" in out


def test_a_vendor_keeps_its_name_beside_an_owners_longer_one(lot):
    from operations.models import Vendor

    _named(make_member(lots=[lot]), "Fictional Mountain Range LLC")
    Vendor.objects.create(name="Fictional Mountain")
    assert mask("Fictional Mountain mowed on Friday") == "Fictional Mountain mowed on Friday"
    assert mask("Fictional Mountain Range paid on Friday") == "Lot 117 paid on Friday"


def test_two_streets_with_one_name_never_mix_up_their_homes(lot):
    LotFactory(number=118, street_address="165 Imaginary Orchard Lane")
    LotFactory(number=119, street_address="167 Imaginary Orchard Lane")
    assert mask("At 165 Imaginary Orchard Way today") == "At Lot 117 today"
    assert mask("At 165 Imaginary Orchard Ln today") == "At Lot 118 today"
    assert mask("Imaginary Orchard Lane 165") == "Lot 118"
    assert mask("At 165 Imaginary Orchard today") == f"At {AN_ADDRESS} today"  # which one?
    assert mask("At 167 Imaginary Orchard today") == "At Lot 119 today"
    assert mask("At 167 Imaginary Orchard Way today") == f"At {AN_ADDRESS} today"
    assert mask("Imaginary Orchard Way 167") == AN_ADDRESS
    LotFactory(number=120, street_address="165A Imaginary Orchard Way")
    assert mask("Imaginary Orchard Lane 165A") == "Lot 118"


@pytest.mark.parametrize(
    "company",
    ["Elm Lane Holdings LLC", "Elm Lane 14 Trust", "Elm Lane 2020 LLC", "Elm Lane L.L.C."],
)
def test_an_owner_named_after_a_street_is_never_shown(lot, company):
    LotFactory(number=5, street_address="3 Elm Lane")
    _named(make_member(lots=[lot]), company)
    assert mask(f"Dues from {company} are late").startswith("Dues from Lot 117")
    assert "Lot 5" not in mask(f"Invoice 3 {company} is late")
    for text in ("Elm Lane homes got mailboxes", "The Elm Lane family picnic", "The Elm Lane gate"):
        assert mask(text) == text  # the street's, nobody's name


@pytest.mark.parametrize(
    ("company", "text", "expected"),
    [
        ("Elm Lane LLC", "3 Elm Lane, co-owner absent", "Lot 5, co-owner absent"),
        ("Elm Lane LLC", "3 Elm Lane, partners agree", "Lot 5, partners agree"),
        ("Elm LLC", "The 3 Elm family", "The Lot 5 family"),
        ("Elm Lane Holdings LLC", "The Elm Lane 3 fence", "The Lot 5 fence"),
        ("Elm Lane Holdings LLC", "The Elm Lane holdings llc fence", "Lot 117 fence"),
        ("Elm Lane Properties LLC", "Dues from Elm Lane Properties", "Dues from Lot 117"),
        ("Elm Lane Realty Group", "Dues from Elm Lane Realty", "Dues from Lot 117"),
        ("3 Elm Lane LLC", "Dues from 3 Elm Lane LLC", "Dues from Lot 117"),
        ("3 Elm Lane LLC", "At 3 Elm Lane today", "At Lot 5 today"),
        ("3 Elm Lane L.L.C.", "The 3 Elm Lane LLC fence", "Lot 117 fence"),
        ("Elm Lane L.L.C.", "Elm_Lane_L.L.C._deed.pdf", "Lot 117._deed.pdf"),
        (
            "Elm Lane Trust",
            "Gate at 3 Elm Lane, trust the vendor",
            "Gate at Lot 5, trust the vendor",
        ),
        ("Elm Lane Gardens LLC", "At 3 Elm Lane, gardens dry", "At Lot 5, gardens dry"),
        ("Elm Lane Gardens LLC", "Elm Lane Gardens paid", "Lot 117 paid"),
    ],
)
def test_a_homes_address_and_a_company_named_after_its_street(lot, company, text, expected):
    LotFactory(number=5, street_address="3 Elm Lane")
    _named(make_member(lots=[lot]), company)
    assert mask(text) == expected


def test_a_number_sign_after_a_street_is_that_streets(lot):
    LotFactory(number=5, street_address="3 Elm Lane")
    LotFactory(number=6, street_address="8 Oak Court")
    assert mask("Elm Lane #3 oak trees removed") == "Lot 5 oak trees removed"
    assert mask("Elm Lane No. 3 Oak tree down") == "Lot 5 Oak tree down"
    assert "Lot 5" not in mask("Elm Lane, #8 Oak Court")


def test_an_owner_named_like_a_street_and_a_plain_word_is_never_shown(lot):
    LotFactory(number=5, street_address="3 Elm Lane")
    _named(make_member(lots=[lot]), "Elm Lane Properties")
    assert mask("Dues from Elm Lane Properties") == "Dues from Lot 117"
    assert mask("The Elm Lane Properties check") == "Lot 117 check"
    assert mask("Elm Lane homes got mailboxes") == "Elm Lane homes got mailboxes"


@pytest.mark.parametrize("name", ["Quill Holdings", "Quill"])
def test_an_owners_company_that_is_also_a_vendor_stays_the_owners(lot, name):
    from operations.models import Vendor

    _named(make_member(lots=[lot]), "Quill Holdings LLC")
    Vendor.objects.create(name=name)
    Vendor.objects.create(name="Quill Construction Inc")  # another company
    assert mask(f"{name} invoice") == "Lot 117 invoice"
    assert mask("Quill Construction Inc mowed") == "Quill Construction Inc mowed"


def _found(monkeypatch, board, query, *, more=False, rows=1, **result):
    from types import SimpleNamespace

    from core import search as portal_search

    row = {"title": "Fence", "detail": "", "snippet": "", "url": "/", **result}
    hidden = {"title": "Reyes", "detail": "", "snippet": "", "url": "/"}
    group = SimpleNamespace(
        area=SimpleNamespace(key="documents", label="Documents"),
        more=more,
        results=[*[SimpleNamespace(**row)] * rows, SimpleNamespace(**hidden)][:10],
    )
    monkeypatch.setattr(portal_search, "search", lambda user, q: [group])
    return connector_reads.search(board, {"query": query})


def test_a_word_only_in_a_cut_off_end_confirms_nothing(board, owner, monkeypatch):
    out = _found(monkeypatch, board, "alexan", snippet="The gate was fixed by Morgan Alexan…")
    assert out["items"] == []


def test_more_in_never_hints_at_a_result_left_out(board, owner, monkeypatch):
    out = _found(monkeypatch, board, "fence", more=True)
    assert out["total"] == 1 and out["more_in"] == []
    # Ten listed: the same answer, whether or not the page has an eleventh.
    full = [_found(monkeypatch, board, "fence", more=more, rows=10) for more in (False, True)]
    assert full[0] == full[1] and full[0]["more_in"] == ["Documents"]
