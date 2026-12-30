"""No letter goes to a home its reader sold or left (D-RIGHT-HOME, owner 2026-12-28: "we
can't mail a letter to the wrong recipients"): asked again at the moment of sending.
Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from comms import papermail, print_mail
from comms.tests.test_print_mail import w  # noqa: F401
from community import right_home
from community.models import ContactProfile, Ownership
from community.services import postal_address
from community.tests.factories import LotFactory, make_member
from documents import board_letters as bl
from documents.tests.test_board_letters import WORDING, board, board2  # noqa: F401
from documents.tests.test_esign import fresh, name_of, person_of
from documents.tests.test_letter_ways import PLAIN, act, key, page_of, signed_letter

pytestmark = pytest.mark.django_db

HOME = "1 Alpha Way\nAnytown, PA 19380"
ELSEWHERE = {
    "mail_to_home": False,
    "mail_street": "8 Far Road",
    "mail_city": "Othertown",
    "mail_state": "PA",
    "mail_zip": "19000",
}
TYPED_HOME = {
    **ELSEWHERE,
    "mail_street": "1 Alpha Way",
    "mail_city": "Anytown",
    "mail_zip": "19380",
}


def sell(user, lot):
    today = timezone.localdate()
    Ownership.objects.unscoped("test").filter(person=person_of(user), lot=lot).update(
        start_date=today - datetime.timedelta(days=90), end_date=today - datetime.timedelta(days=1)
    )


def mail_at(user, **fields):
    profiles = ContactProfile.objects.unscoped("test")
    profiles.update_or_create(person=person_of(user), defaults=fields)


def streets(w):  # noqa: F811
    """The street of every recipient PostGrid was given."""
    import json

    contacts = [json.loads(c["data"]) for c in w["fake"].calls if c["url"].endswith("/contacts")]
    return [c["addressLine1"] for c in contacts if c["addressLine1"] != "9 Office Park"]


@pytest.fixture
def letter(client, w, board, board2):  # noqa: F811
    chosen = {"owner": key(w["owner_a"], w["lot_a"]), "recipient_name": "", "recipient_address": ""}
    return signed_letter(client, board, board2, **chosen)


# --- Board letters ----------------------------------------------------------------------------


def test_a_letter_to_the_owner_of_today_goes(w, letter, board):  # noqa: F811
    assert bl.address_doubt(bl.state(letter).version) is None
    bl.mail_by_service(letter, actor=board, mail_class=bl.FIRST_CLASS)
    assert streets(w) == ["1 Alpha Way"]


def test_a_letter_is_never_mailed_to_the_home_its_owner_sold(client, w, letter, board):  # noqa: F811
    sell(w["owner_a"], w["lot_a"])
    make_member(lots=[w["lot_a"]])  # the buyer
    text = page_of(client, board, letter)
    assert 'data-testid="letter-wrong-address"' in text and 'data-testid="mail-service"' not in text
    text = act(client, letter, "mail_service", mail_class=bl.FIRST_CLASS, address_seen=HOME)
    assert "sold or left" in text
    assert w["fake"].letters() == [] and bl.state(letter).status == bl.SIGNED


def test_a_changed_address_is_shown_and_the_letter_waits_for_a_yes(client, w, letter, board):  # noqa: F811
    mail_at(w["owner_a"], **ELSEWHERE)
    text = page_of(client, board, letter)
    assert "gets mail at 8 Far Road, Othertown, PA 19000 today" in text
    assert "Not sent." in act(client, letter, "mail_service", mail_class=bl.FIRST_CLASS)
    assert w["fake"].letters() == []
    # A yes to an address that has changed again since is not one to today's.
    with pytest.raises(bl.LetterError, match="8 Far Road"):
        bl.mail_by_service(letter, actor=board, mail_class=bl.FIRST_CLASS, address_seen="7 Old Rd")
    seen = "8 Far Road\r\nOthertown, PA 19000"
    act(client, letter, "mail_service", mail_class=bl.FIRST_CLASS, address_seen=seen)
    assert streets(w) == ["1 Alpha Way"]


def test_a_sale_while_the_letter_is_being_sent_stops_it(w, letter, board, monkeypatch):  # noqa: F811
    asked = []

    def doubt(version, real=bl.address_doubt):
        found = real(version)
        if not asked:
            sell(w["owner_a"], w["lot_a"])
        asked.append(1)
        return found

    monkeypatch.setattr(bl, "address_doubt", doubt)
    with pytest.raises(bl.LetterError, match="sold or left"):
        bl.mail_by_service(letter, actor=board, mail_class=bl.FIRST_CLASS)
    assert len(asked) == 2 and w["fake"].letters() == []


def test_a_letter_to_a_sold_home_is_not_sent_for_signing(w, board, board2):  # noqa: F811
    fields = {**PLAIN, "recipient_name": "", "recipient_address": "", "signers": ["board"]}
    made = bl.create(actor=board, owner=key(w["owner_a"], w["lot_a"]), **fields)
    bl.agree(made, actor=board2, version_number=1)
    sell(w["owner_a"], w["lot_a"])
    with pytest.raises(bl.LetterError, match="Not sent for signing"):
        bl.send_for_signing(made, actor=board)


def test_a_typed_name_of_an_earlier_owner_is_caught_too(client, w, board, board2):  # noqa: F811
    typed = {"recipient_name": name_of(w["owner_a"]), "recipient_address": HOME}
    made = signed_letter(client, board, board2, **typed)
    assert bl.address_doubt(bl.state(made).version) is None
    sell(w["owner_a"], w["lot_a"])
    with pytest.raises(bl.LetterError, match="sold or left"):
        bl.mail_by_service(made, actor=board, mail_class=bl.FIRST_CLASS)


def test_a_letter_to_a_company_has_no_doubt(board, board2):  # noqa: F811
    made = bl.create(actor=board, **WORDING, signers=["board"])
    assert bl.address_doubt(bl.state(made).version) is None


# --- Paper mail -------------------------------------------------------------------------------


def prepared(w, *, kept: bool):  # noqa: F811
    group = {
        "lot": w["lot_a"],
        "people": [person_of(w["owner_a"]).pk],
        "names": [name_of(w["owner_a"])],
        "address": HOME,
        "fixed": kept,
    }
    mailing = papermail._unsaved(
        papermail.source_defaults(),
        subject="Your home",
        body="Hello.",
        everyone=False,
        lot_id=w["lot_a"].pk,
        groups=[group],
    )
    mailing.created_by = w["board"]
    mailing.save()
    return mailing


@pytest.mark.parametrize("kept", [False, True])
def test_mail_prepared_before_a_sale_does_not_go_to_the_sold_home(client, w, kept):  # noqa: F811
    mail_at(w["owner_a"], **TYPED_HOME)
    mailing = prepared(w, kept=kept)
    assert papermail.letters(mailing)[0]["address"] == HOME
    sell(w["owner_a"], w["lot_a"])
    (one,) = papermail.letters(mailing)
    assert one["address"] == ""
    with pytest.raises(print_mail.PrintMailError):
        print_mail.send(mailing, actor=w["board"], category=w["postage"])
    assert w["fake"].letters() == []
    if kept:
        fresh(client, w["board"])
        text = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
        assert "sold or left" in text


def test_a_home_sold_is_no_address_for_letters_about_another_home(w):  # noqa: F811
    """Two homes; the first one's address typed as their own, and that home sold."""
    owner, other = w["owner_a"], LotFactory(street_address="5 Gamma Way\nAnytown, PA 19380")
    Ownership.objects.unscoped("test").create(
        person=person_of(owner), lot=other, start_date=timezone.localdate()
    )
    mail_at(owner, **TYPED_HOME)
    mailing = prepared(w, kept=False)
    mailing.groups[0]["lot"] = other.pk
    assert papermail.letters(mailing)[0]["address"] == HOME
    sell(owner, w["lot_a"])
    assert papermail.letters(mailing)[0]["left_home"] == "1 Alpha Way"


def test_an_address_of_their_own_still_gets_mail_after_a_sale(w):  # noqa: F811
    mail_at(w["owner_a"], **ELSEWHERE)
    mailing = prepared(w, kept=False)
    sell(w["owner_a"], w["lot_a"])
    print_mail.send(mailing, actor=w["board"], category=w["postage"])
    assert streets(w) == ["8 Far Road"]


def test_a_mailing_already_mailed_keeps_the_address_it_went_to(w):  # noqa: F811
    mailing = prepared(w, kept=True)
    papermail.record_mailed(mailing, actor=w["board"], mailed_on=timezone.localdate())
    sell(w["owner_a"], w["lot_a"])
    assert papermail.letters(mailing)[0]["address"] == HOME


def test_a_typed_home_address_stops_counting_once_the_home_is_sold(w):  # noqa: F811
    person = person_of(w["owner_a"])
    mail_at(w["owner_a"], **TYPED_HOME)
    assert postal_address(person, w["lot_a"]) == (HOME, "structured")
    sell(w["owner_a"], w["lot_a"])
    assert postal_address(person, w["lot_a"]) == ("", "none")


# --- Comparing addresses ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("address", "street", "same"),
    [
        (HOME, "1 Alpha Way", True),
        ("1 ALPHA WAY, Anytown, PA 19380", "1 Alpha Way", True),
        ("Pat Example\n1 Alpha Way.\nAnytown, PA 19380", "1 Alpha Way, Anytown, PA 19380", True),
        ("11 Alpha Way\nAnytown, PA 19380", "1 Alpha Way", False),
        ("1 Alpha Way, Unit 2\nAnytown, PA 19380", "1 Alpha Way, Unit 3", False),
        ("5 Oak Lane\nApt B\nAnytown, PA 19380", "5 Oak Lane\nApt B\nAnytown, PA 19380", True),
        ("5 Oak Ln, Apt B\nAnytown, PA 19380", "5 Oak Lane\nApt B\nAnytown, PA 19380", True),
        ("5 Oak Lane\nApt C\nAnytown, PA 19380", "5 Oak Lane\nApt B\nAnytown, PA 19380", False),
        ("5 Oak Lane\nApt C\nAnytown, PA 19380", "5 Oak Lane", False),
        ("12\u00bd Main St\nAnytown, PA 19380", "12 Main St", False),
        ("12 1/2 Main St\nAnytown, PA 19380", "12\u00bd Main St", True),
        ("1 Alpha Way\nOthertown, PA 19000", "1 Alpha Way, Anytown, PA 19380", False),
        ("1 Alpha Way\nOthertown, PA 19000", "1 Alpha Way", True),
        ("1 Alpha Way\nAnytown\nPA 19380", "1 Alpha Way", True),
        ("1 Alpha Way\nAnytown, Pennsylvania 19380", "1 Alpha Way", True),
        ("1 Alpha Way\nAnytown, PA 19380\n610-555-0100", "1 Alpha Way", True),
        ("1 Alpha Way\nLot 7\nAnytown, PA 19380", "1 Alpha Way", True),
        ("1 Alpha Way Anytown, PA 19380", "1 Alpha Way", True),
        ("Alpha Way\nAnytown, PA 19380", "Alpha Way", True),
        ("5 Oak Lane\nApt C\nAnytown\nPA 19380", "5 Oak Lane\nApt B", False),
        ("", "1 Alpha Way", False),
        (HOME, "", False),
        # An apartment, a floor or a lot on a line of its own.
        ("5 Oak Ln\n2nd Floor", "5 Oak Ln\n3rd Floor", False),
        ("5 Oak Ln\nFl 2", "5 Oak Ln\n2nd Floor", True),
        ("5 Oak Ln\nRear", "5 Oak Ln\nFront", False),
        ("5 Oak Ln Rear", "5 Oak Ln\nRear", True),
        ("Lot 14 Oak Lane\nAnytown, PA 19380", "Lot 12 Oak Lane", False),
        ("Lot 12 Oak Ln\nAnytown, PA 19380", "Lot 12 Oak Lane", True),
        ("12 Park Rd Lot 9", "12 Park Rd Lot 7", False),
        ("12 Park Rd", "12 Park Rd Lot 7", True),
        ("5 Oak Ln\nLot 3", "Lot 7", False),
        ("Lot 7\n1 Alpha Way", "1 Alpha Way", True),
        # All on one line, with and without commas.
        ("5 Oak Ln, Apt C, Anytown, PA 19380", "5 Oak Ln", False),
        ("5 Oak Ln Apt C Anytown, PA 19380", "5 Oak Ln", False),
        ("5 Oak Ln # C Anytown, PA 19380", "5 Oak Ln", False),
        ("1 Alpha Way Extension, Anytown, PA 19380", "1 Alpha Way", False),
        ("1 Alpha Way Extension Anytown, PA 19380", "1 Alpha Way", False),
        (HOME, "1 Alpha Way Anytown, PA 19380", True),
        ("1 Alpha Way Anytown, PA 19380", "1 Alpha Way Anytown, PA 19380", True),
        ("1 Alpha Ct\nAnytown, PA 19380", "1 Alpha Way Anytown, PA 19380", False),
        ("1 Alpha Ct Anytown, PA 19380", "1 Alpha Way Anytown, PA 19380", False),
    ],
)
def test_whether_an_address_is_a_home(address, street, same):
    assert right_home.at_home(address, street) is same


def test_the_same_address_typed_two_ways():
    assert right_home.same_address("4 Oak Street\nAnytown, PA 19380", "4 Oak St, Anytown, PA 19380")
    assert right_home.same_address(
        "4 Oak Street\nAnytown, PA 19380", "4 OAK ST\nAnytown, PA 19380-1234"
    )
    assert not right_home.same_address("4 Oak St\nAnytown, PA 19380", "5 Oak St\nAnytown, PA 19380")


def test_a_letter_whose_file_changed_while_it_was_prepared_is_not_sent(
    w,  # noqa: F811
    letter,
    board,  # noqa: F811
    monkeypatch,
):
    """The daily job files a copy without the Signing Details sheet: the paper and the
    letter's page never show two different files."""
    from types import SimpleNamespace

    prepared = bl.mail_copy

    def filed_meanwhile(st):
        sheet = prepared(st)
        monkeypatch.setattr(bl.LetterState, "final", SimpleNamespace(version=None))
        return sheet

    monkeypatch.setattr(bl, "mail_copy", filed_meanwhile)
    with pytest.raises(bl.LetterError, match="file changed just now"):
        bl.mail_by_service(letter, actor=board, mail_class=bl.FIRST_CLASS)
    assert streets(w) == []
