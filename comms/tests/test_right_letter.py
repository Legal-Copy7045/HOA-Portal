"""The right letter to the right house (D-RIGHT-HOME, owner 2026-12-28: "we can't mail a
letter to the wrong recipients"): every PDF is read back against the recipient PostGrid is
given, and PostGrid's own record against both. Fictional data only."""

from __future__ import annotations

import json
from datetime import date

import pytest

from arc.tests.test_owner_feedback_088 import _neighbors_state
from arc.tests.test_signoffs import w as nw  # noqa: F401
from audit.models import AuditEvent
from comms import combine, papermail, postgrid, print_mail, recipient_check
from comms.tests.service_mail import through_postgrid
from comms.tests.test_print_mail import w  # noqa: F401
from community.tests.factories import LotFactory, make_member
from core import pdf, pdf_check

pytestmark = pytest.mark.django_db

PAT = postgrid.Address("Pat Example", "1 Alpha Way", "", "Anytown", "PA", "19380")


def everyone(w, subject="Pool opening"):  # noqa: F811
    return papermail.create_mailing(
        actor=w["board"],
        defaults=papermail.source_defaults(),
        subject=subject,
        body="The pool opens Saturday.",
        everyone=True,
        lot_id=None,
    )


@pytest.fixture
def homes(w):  # noqa: F811
    """Homes and names that are easily mistaken for each other."""
    for number in ("11", "12", "21", "111"):
        lot = LotFactory(street_address=f"{number} Alpha Way\nAnytown, PA 19380")
        user = make_member(lots=[lot])
        user.person.first_name, user.person.last_name = "Jamie", f"Sample{'s' * (number == '12')}"
        user.person.save()
    return w


def handed_over(fake) -> list[tuple[dict, str]]:
    """(the recipient, the words PostGrid was sent) of each letter, in order."""
    contacts, out = {}, []
    ids = iter(fake.contacts)
    for call in fake.calls:
        if call["method"] == "POST" and call["url"].endswith("/contacts"):
            contacts[next(ids)] = json.loads(call["data"])
        if call["method"] == "POST" and call["url"].endswith("/letters"):
            to = call["data"].split(b'name="to"\r\n\r\n', 1)[1].split(b"\r\n", 1)[0].decode()
            out.append((contacts[to], call["data"]))
    return out


@pytest.fixture
def made(monkeypatch):
    """{the finished PDF's words: ...} as the portal made them, before the addresses go."""
    seen = []

    def printed(data, to, real=recipient_check.printed_for):
        seen.append((" ".join(run.text for run in pdf_check.read(data)[0].runs), to))
        return real(data, to)

    monkeypatch.setattr(recipient_check, "printed_for", printed)
    return seen


def test_every_letter_of_a_shuffled_mailing_goes_to_its_own_home(homes, made, monkeypatch):
    mailing = everyone(homes)
    mailing.groups.reverse()
    real = print_mail.plan

    def shuffled(*args, **kwargs):
        out = real(*args, **kwargs)
        out.pieces = out.pieces[1::2] + out.pieces[::2]
        return out

    monkeypatch.setattr(print_mail, "plan", shuffled)
    print_mail.send(mailing, actor=homes["board"], category=homes["postage"])
    sent = handed_over(homes["fake"])
    assert len(sent) == len(made) == 6
    for (contact, _data), (words, to) in zip(sent, made, strict=True):
        assert contact["addressLine1"] == to.line1 and to.line1 in words and to.name in words
    assert len({contact["addressLine1"] for contact, _data in sent}) == 6


def test_a_letter_of_another_home_stops_the_mailing(homes, monkeypatch):
    mailing = everyone(homes)
    real = papermail.one_letter_pdf
    letters = papermail.letters(mailing)

    def swapped(m, letter, *, final=False):
        return real(m, letters[0] if letter["index"] == letters[2]["index"] else letter)

    monkeypatch.setattr(papermail, "one_letter_pdf", swapped)
    with pytest.raises(print_mail.PrintMailError, match="does not show the name and address") as e:
        print_mail.send(mailing, actor=homes["board"], category=homes["postage"])
    assert "2 of 2 letter(s) already accepted were canceled" in str(e.value)
    assert len(homes["fake"].letters()) == 2 and papermail.closing_event(mailing) is None


def test_postgrid_recording_another_home_stops_the_mailing(homes):
    mailing = everyone(homes)
    homes["fake"].records = {"addressLine1": "99 ALPHA WY"}
    with pytest.raises(print_mail.PrintMailError, match="recorded another name or address"):
        print_mail.send(mailing, actor=homes["board"], category=homes["postage"])
    assert len(homes["fake"].letters()) == 1
    assert [c for c in homes["fake"].calls if c["method"] == "DELETE"]
    event = AuditEvent.objects.get(action="mailing.wrong_recipient")
    assert set(event.metadata) == {"provider", "order_id"}
    homes["fake"].records = {}
    print_mail.send(mailing, actor=homes["board"], category=homes["postage"])


def test_a_retry_after_a_failure_still_matches_each_home(homes, made):
    mailing = everyone(homes)
    homes["fake"].fail_letter_after = 3
    with pytest.raises(print_mail.PrintMailError):
        print_mail.send(mailing, actor=homes["board"], category=homes["postage"])
    homes["fake"].fail_letter_after = None
    made.clear()
    print_mail.send(mailing, actor=homes["board"], category=homes["postage"])
    again = handed_over(homes["fake"])[-6:]
    assert [c["addressLine1"] for c, _d in again] == [to.line1 for _words, to in made]


def test_a_repeated_key_answered_with_an_older_address_is_told(w):  # noqa: F811
    """PostGrid answers a repeated key with its first order, and that one's address."""

    def ask(to):
        lines = [to.name, to.line1, f"{to.city}, {to.state} {to.zip}"]
        with pdf.layout(pdf.STAMPED):
            data = pdf.render(
                pdf.letter_opening(recipient=lines, date=date(2026, 12, 28), subject="Hello")
            )
        return postgrid.create_letter(
            to=to,
            sender=PAT,
            pdf_bytes=data,
            mailing_class=postgrid.FIRST_CLASS,
            double_sided=False,
            idempotency_key="k" * 32,
            description="test",
            metadata={},
        )

    assert ask(PAT).wrong_to is False
    moved = postgrid.Address("Pat Example", "8 Far Road", "", "Othertown", "PA", "19000")
    assert ask(moved).wrong_to is True


def test_a_combined_envelope_never_takes_another_homes_letter(w, monkeypatch):  # noqa: F811
    combined = combine.create([everyone(w), everyone(w, "Snow removal")], actor=w["board"])
    letters = papermail.letters(combined)
    real = combine._part_letter
    monkeypatch.setattr(combine, "_part_letter", lambda part, index: real(part, 0))
    combine.envelope_pdf(combined, letters[0])
    with pytest.raises(papermail.PaperMailError, match="no longer for the same people"):
        combine.envelope_pdf(combined, letters[1])
    with pytest.raises(print_mail.PrintMailError, match="canceled"):
        print_mail.send(combined, actor=w["board"], category=w["postage"])


# --- Comparing --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "same"),
    [
        ({}, True),
        ({"firstName": "PAT EXAMPLE", "addressLine1": "1 ALPHA WY", "city": "ANYTOWN"}, True),
        ({"firstName": "Pat", "lastName": "Example"}, True),
        ({"firstName": "", "companyName": "Pat Example"}, True),
        ({"postalOrZip": "19380-1234"}, True),
        ({"postalOrZip": "19382"}, True),  # a ZIP code USPS corrected, the same town
        ({"city": "Westtown"}, True),  # the town's postal name, the same ZIP code
        ({"addressLine1": "1 Alhpa Way"}, None),
        ({"addressLine1": "11 Alpha Way"}, False),
        ({"addressLine1": "1 Beta Way"}, False),
        ({"addressLine2": "Apt 2"}, False),
        ({"firstName": "Chris Example"}, False),
        ({"city": "Othertown", "postalOrZip": "19000"}, False),
        ({"addressLine1": ""}, False),
    ],
)
def test_the_recipient_postgrid_records(changes, same):
    contact = {
        "firstName": "Pat Example",
        "addressLine1": "1 Alpha Way",
        "city": "Anytown",
        "provinceOrState": "PA",
        "postalOrZip": "19380",
    }
    assert recipient_check.recorded_for({**contact, **changes}, PAT) is same


def test_a_street_with_a_number_for_a_name():
    to = postgrid.Address("Pat Example", "4 First Street", "Unit 2", "Anytown", "PA", "19380")
    contact = {"firstName": "PAT EXAMPLE", "city": "ANYTOWN", "postalOrZip": "19380"}
    assert recipient_check.recorded_for({**contact, "addressLine1": "4 1ST ST UNIT 2"}, to)
    assert not recipient_check.recorded_for({**contact, "addressLine1": "4 2ND ST UNIT 2"}, to)


def test_a_file_that_is_no_letter_names_nobody():
    assert not recipient_check.printed_for(b"%PDF-1.4 test", PAT)


@pytest.mark.parametrize(
    ("page", "names"),
    [
        ("Pat Sample\n2 Beta Way\nUnit 2\nAnytown, PA 19380\nDear Pat,", True),
        ("PAT SAMPLE, 2 BETA WAY, UNIT 2, ANYTOWN PA 19380-1234", True),
        ("Pat Sample\n12 Beta Way\nUnit 2\nAnytown, PA 19380", False),  # a longer house number
        ("Pat Sample\n2 Beta Way\nUnit 21\nAnytown, PA 19380", False),  # the next apartment
        ("Pat Sample\n2 Beta Way\nAnytown, PA 19380", False),  # no apartment
        ("Pat Samples\n2 Beta Way\nUnit 2\nAnytown, PA 19380", False),  # another name
        ("Expat Sample\n2 Beta Way\nUnit 2\nAnytown, PA 19380", False),
        # The right street in another town, under the association's address in this one.
        (
            "HOA, 1 Oak Rd, Anytown, PA 19380\nPat Sample\n2 Beta Way\nUnit 2\nElsewhere, PA 1",
            False,
        ),
    ],
)
def test_a_page_names_the_whole_address_and_no_other(page, names):
    to = postgrid.parse_address("Pat Sample", ["2 Beta Way", "Unit 2", "Anytown, PA 19380"])
    assert (to.line1, to.line2) == ("2 Beta Way", "Unit 2")
    assert recipient_check.text_names(page, to) is names


@pytest.mark.parametrize(
    ("asked", "recorded", "same"),
    [
        # The way USPS writes the same street.
        ("12 Fox Crossing", "12 FOX XING", True),
        ("12 Elm Point", "12 ELM PT", True),
        ("12 Elm Turnpike", "12 ELM TPKE", True),
        ("12 Main Street Northwest", "12 MAIN ST NW", True),
        ("Post Office Box 12", "PO BOX 12", True),
        ("P.O. Box 12", "PO BOX 12", True),
        ("11 Eleventh Street", "11 11TH ST", True),
        ("One Main Street", "1 MAIN ST", True),
        ("123A Main St", "123 A MAIN ST", True),
        ("12-B Main St", "12B MAIN ST", True),
        ("12 Saint James Ct", "12 ST JAMES CT", True),
        ("12 Route 52", "12 US HIGHWAY 52", True),
        ("5 Oak Lane, Apt B", "5 OAK LN APT B", True),
        ("5 Oak Lane, Apt 4", "5 OAK LN # 4", True),
        ("5 Oak Lane, 2nd Floor", "5 OAK LN FL 2", True),
        ("12 Main St", "12 N MAIN ST", True),  # USPS adds a direction that was missing
        ("12 Lakeview Dr", "12 LAKE VIEW DR", True),
        ("12 Fox Hill", "12 FOX HILL RD", True),
        ("12 Deer Run", "12 DEER RUN LN", True),
        ("12 O'Hara St", "12 O HARA ST", True),
        ("5 Oak Lane 4B", "5 OAK LN APT 4B", True),
        ("5 Oak Lane, Apt 2-E", "5 OAK LN APT 2E", True),
        ("5 Oak Lane, Basement", "5 OAK LN BSMT", True),
        ("12 State Route 8", "12 SR 8", True),
        ("12 US-1", "12 US HIGHWAY 1", True),
        ("Rural Route 2 Box 5", "RR 2 BOX 5", True),
        ("12 Twenty-First Street", "12 21ST ST", True),
        ("12\u00bd Main St", "12 1/2 MAIN ST", True),
        ("12 Oak Ln Bldg 2 Apt 3", "12 OAK LN APT 3 BLDG 2", True),
        ("12 Lake View Drive", "12 LAKEVIEW DR", True),
        ("12 Lakeview Drive", "12 LAKE VIEW DR", True),
        ("12 Oakhill Lane", "12 OAK HILL LN", True),
        ("12 Red Bluff", "12 RED BLF", True),
        ("12 Pine Crest", "12 PINE CRST", True),
        ("12 Valley Forge", "12 VALLEY FRG", True),
        ("12 Long Island", "12 LONG IS", True),
        ("5 Oak Ln, 2nd Floor, Apt 3", "5 OAK LN FL 2 APT 3", True),
        ("1420 PA-52", "1420 STATE ROUTE 52", True),
        ("1420 Pennsylvania Route 52", "1420 STATE ROUTE 52", True),
        ("12 St Andrews", "12 ST ANDREWS DR", True),
        ("12 Mount Vernon", "12 MT VERNON RD", True),
        ("12 Ridge", "12 RIDGE RD", True),
        ("12 Pine", "12 PINE ST", True),
        ("12 Court", "12 COURT ST", True),
        ("1420 Rt 52A", "1420 STATE ROUTE 52A", True),
        ("1420 Hwy 52-A", "1420 HIGHWAY 52A", True),
        ("12 Main St", "12 MAINE ST", None),  # a letter off: not confirmed
        ("12 Washington", "12 FORT WASHINGTON", None),
        ("12 Orchrad Way", "12 ORCHARD WAY", None),
        # Another home.
        ("12 Oak Ln Bldg 2 Apt 3", "12 OAK LN BLDG 3 APT 2", False),
        ("12 Route 5 Apt 8", "12 US HIGHWAY 8 APT 5", False),
        ("12 County Road 5", "5 COUNTY ROAD 12", False),
        ("PO Box A", "PO BOX B", False),
        ("5 Independence Boulevard, Upper", "5 INDEPENDENCE BLVD LOWR", False),
        ("12 Twenty-First Street", "12 22ND ST", False),
        ("12 Fox Hill", "12 FOX LN", False),
        ("5 Oak Lane, Apt B", "5 OAK LN APT C", False),
        ("5 Oak Lane, Apt B", "5 OAK LN", False),
        ("12 N Main St", "12 S MAIN ST", False),
        ("12 Oak Ct", "12 OAK LN", False),
        ("12 Court", "12 RIDGE", False),
        ("1420 Route 52A", "1420 ROUTE 52B", False),
        ("PO Box 12", "PO BOX 21", False),
        ("12 First Street", "12 2ND ST", False),
    ],
)
def test_the_street_postgrid_records(asked, recorded, same):
    to = postgrid.Address("Pat Example", asked, "", "Anytown", "PA", "19380")
    contact = {**postgrid._contact_body(to), "addressLine1": recorded}
    assert recipient_check.recorded_for(contact, to) is same


@pytest.mark.parametrize("name", ["C/O First Example Realty", "C/O 1st Choice Realty"])
def test_a_care_of_name_with_a_number_is_no_street(name):
    to = postgrid.Address("Pat Example", name, "12 Main St", "Anytown", "PA", "19380")
    contact = postgrid._contact_body(to)
    assert recipient_check.recorded_for(contact, to)
    assert not recipient_check.recorded_for({**contact, "companyName": "C/O Another"}, to)


def test_a_basement_on_the_page_is_another_address():
    to = postgrid.Address("Pat Example", "12 Oak Ln", "", "Anytown", "PA", "19380")
    page = "Pat Example\n12 Oak Ln\n{}Anytown, PA 19380"
    assert recipient_check.text_names(page.format(""), to)
    assert not recipient_check.text_names(page.format("Basement\n"), to)


@pytest.mark.parametrize("said", [{}, {"to": None}, {"to": {}}, {"to": {"city": "Anytown"}}])
def test_an_answer_that_names_nobody_is_not_another_recipient(said):
    to = postgrid.Address("Pat Example", "12 Oak Ln", "", "Anytown", "PA", "19380")
    assert postgrid._recorded_right(said, to, "contact_1") is None
    assert postgrid._recorded_right({"to": {"id": "contact_1"}}, to, "contact_1") is True


def test_a_long_name_and_a_half_number_are_found_on_their_own_page():
    long = "The Trustees of the Example Family Revocable Living Trust for the Benefit of " + (
        "Pat Example and Sam Example and Lee Example"
    )
    half = "12\u00bd Alpha Way"
    for name, line in ((long, "12 Alpha Way"), ("Pat Example", half)):
        to = postgrid.parse_address(name, [line, "Anytown, PA 19380"])
        assert recipient_check.text_names(f"{name}\n{line}\nAnytown, PA 19380", to)
        assert not recipient_check.text_names(f"Kim Other\n{line}\nAnytown, PA 19380", to)
        assert not recipient_check.text_names(f"{name}\n14 Alpha Way\nAnytown, PA 19380", to)


def test_a_name_inside_another_is_somebody_else():
    ann = postgrid.Address("Ann Lee", "1 Alpha Way", "", "Anytown", "PA", "19380")
    contact = {**postgrid._contact_body(ann), "firstName": "Joann Leeson"}
    assert not recipient_check.recorded_for(contact, ann)


def test_the_apartment_on_a_long_street_is_compared():
    to = postgrid.Address(
        "Pat Example", "1200 Martin Luther King Boulevard, Apt 4", "", "Anytown", "PA", "19380"
    )
    page = "Pat Example\n1200 Martin Luther King Boulevard, Apt {}\nAnytown, PA 19380"
    assert recipient_check.text_names(page.format(4), to)
    assert not recipient_check.text_names(page.format(7), to)
    assert not recipient_check.text_names(page.format(41), to)
    # Cut by the portal's own letter, and the page says so.
    cut = "Pat Example\n1200 Martin Luther King Boule...\nAnytown, PA 19380"
    assert recipient_check.text_names(cut, to)
    assert not recipient_check.text_names(cut.replace("...", ""), to)
    # The page has an apartment the recipient doesn't.
    house = postgrid.Address("Pat Example", "1 Alpha Way", "", "Anytown", "PA", "19380")
    page = "Pat Example\n1 Alpha Way\n{}Anytown, PA 19380"
    assert recipient_check.text_names(page.format(""), house)
    assert not recipient_check.text_names(page.format("Apt 3\n"), house)


@pytest.mark.parametrize("layout", [pdf.STAMPED, pdf.PLAIN])
def test_a_name_the_fonts_lack_goes_by_its_address(layout):
    to = postgrid.Address("\u0418\u0432\u0430\u043d", "1 Alpha Way", "", "Anytown", "PA", "19380")

    def letter(road):
        lines = [pdf.readable_name(to.name), road, "Anytown, PA 19380"]
        with pdf.layout(layout):
            return pdf.render(pdf.letter_opening(recipient=lines, date="December 28, 2026"))

    assert recipient_check.printed_for(letter("1 Alpha Way"), to)
    assert not recipient_check.printed_for(letter("11 Alpha Way"), to)


def test_an_unreadable_record_is_no_other_recipient(homes, monkeypatch):
    """PostGrid does not say who it recorded: canceled, but nobody is told of a mix-up."""
    mailing = everyone(homes)
    monkeypatch.setattr(postgrid, "_recorded_right", lambda *a: None)
    with pytest.raises(print_mail.PrintMailError, match="could not confirm that it recorded"):
        print_mail.send(mailing, actor=homes["board"], category=homes["postage"])
    assert [c for c in homes["fake"].calls if c["method"] == "DELETE"]
    assert not AuditEvent.objects.filter(action="mailing.wrong_recipient").exists()


# --- A document that prints no recipient goes behind a page that does --------------------------
# The other one, a resale certificate: ledger/tests/test_resale_correct_0107.py.


def test_the_neighbor_form_goes_through_the_service(nw, settings, monkeypatch):  # noqa: F811
    req = _neighbors_state(nw)
    through_postgrid(settings, monkeypatch, nw["board"], "arc_signoff_form", str(req.pk))
