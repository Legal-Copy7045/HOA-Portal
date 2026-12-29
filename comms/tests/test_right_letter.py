"""The right letter to the right house (D-RIGHT-HOME, owner 2026-12-28: "we can't mail a
letter to the wrong recipients"): every PDF is read back against the recipient PostGrid is
given, and PostGrid's own record against both. Fictional data only."""

from __future__ import annotations

import json
from datetime import date

import pytest

from audit.models import AuditEvent
from comms import combine, papermail, postgrid, print_mail, recipient_check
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
        ({"addressLine1": "1 Alhpa Way"}, True),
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
