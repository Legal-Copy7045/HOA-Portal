"""Missing emails (D54 addendum, owner 2026-12-07): uploading the register
again fills in a missing email for a current owner, conflicts are listed and
change nothing; and the board's "Email on record" box on a person's page.
All data here is fictional."""

from __future__ import annotations

import json
import time
from io import StringIO

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.urls import reverse

from accounts import services as account_services
from accounts.models import Invitation
from audit.models import AuditEvent
from community import register_import as ri
from community import services
from community.models import ContactMethod, ContactMethodKind, Lot, Person, RegisterImport, Role
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from documents.models import ScanResult

pytestmark = pytest.mark.django_db

HEADER = "lot,street_address,owner_name,owner_email,owner_since,ownership_type"
PAT = "1,100 Fictional Lane,Pat Imaginary,{},2019-06-14,"


@pytest.fixture(autouse=True)
def clean_scan(monkeypatch):
    monkeypatch.setattr(ri, "scan", lambda f: (ScanResult.CLEAN, "test"))


def _fresh(client, user):
    """Signed in with a passkey or app check just now (the contact-change rule)."""
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time()}
    ]
    session.save()


def _fresh_request(rf, user):
    request = rf.post("/")
    request.user = user
    request.session = {
        "account_authentication_methods": [{"method": "mfa", "type": "totp", "at": time.time()}]
    }
    return request


@pytest.fixture
def board(client):
    user = make_member(board=True)
    _fresh(client, user)
    return user


def _owner(lot, name, email="", *, since=300):
    """A current owner with no login (as the first import records them)."""
    with system_access("test setup"):
        person = Person.objects.create(display_name=name, email=email)
    services.record_ownership(person=person, lot=lot, start_date=days_ago(since), actor=SYSTEM)
    return person


def _csv(*rows: str) -> SimpleUploadedFile:
    text = HEADER + "\n" + "\n".join(rows) + "\n"
    return SimpleUploadedFile("register.csv", text.encode(), content_type="text/csv")


def _upload(client, upload):
    client.post(reverse("register_import"), {"file": upload})
    return RegisterImport.objects.latest("id")


def _check(client, record):
    return client.get(reverse("register_import_detail", args=[record.pk]))


def _import(client, record, follow=True, choices=None):
    expect = _check(client, record).context["fingerprint"]
    return client.post(
        reverse("register_import_run", args=[record.pk]),
        {"expect": expect, **(choices or {})},
        follow=follow,
    )


def _email(person) -> str:
    with system_access("t"):
        return Person.objects.get(pk=person.pk).email


def _no_personal_data(event) -> None:
    text = json.dumps(event.metadata)
    assert "@" not in text
    assert "Imaginary" not in text and "Madeup" not in text


# --- Re-upload fills in missing emails -----------------------------------------------------


def test_a_reupload_fills_in_a_missing_email(client, board):
    lot = LotFactory(number=1, street_address="100 Fictional Lane")
    pat = _owner(lot, "Pat Imaginary")
    record = _upload(client, _csv(PAT.format("pat.i@example.com")))
    page = _check(client, record)
    result = page.context["result"]
    assert [f["person_id"] for f in result.emails] == [pat.pk]
    assert not page.context["nothing_to_do"]
    assert b"1 email to add" in page.content
    assert b"Already has owners: 1 email to add" in page.content
    response = _import(client, record)
    assert b"Added 1 missing email" in response.content
    assert _email(pat) == "pat.i@example.com"
    with system_access("t"):
        assert Lot.objects.count() == 1
        event = AuditEvent.objects.get(action="register.emails_filled")
        imported = AuditEvent.objects.get(action="register.imported")
    assert event.metadata == {"emails": 1}
    assert imported.metadata["emails"] == 1
    _no_personal_data(event)
    _no_personal_data(imported)
    record.refresh_from_db()
    assert record.counts["emails"] == 1 and record.counts["conflict_list"] == []
    done = _check(client, record)
    assert done.templates[0].name == "community/register_import_done.html"
    assert b"Missing emails added" in done.content


def test_names_match_ignoring_case_spacing_and_the_legal_name(client, board):
    lot = LotFactory(number=1, street_address="100 Fictional Lane")
    pat = _owner(lot, "Pat Imaginary")
    lot2 = LotFactory(number=2, street_address="102 Fictional Lane")
    sam = _owner(lot2, "Sam")
    with system_access("t"):
        Person.objects.filter(pk=sam.pk).update(legal_name="Samuel Q. Madeup")
    record = _upload(
        client,
        _csv(
            "1,100 Fictional Lane,  pat   IMAGINARY ,pat.i@example.com,2019-06-14,",
            "2,102 Fictional Lane,samuel q madeup,sam.m@example.com,2019-06-14,",
        ),
    )
    _import(client, record)
    assert _email(pat) == "pat.i@example.com"
    assert _email(sam) == "sam.m@example.com"


def test_the_first_upload_without_emails_then_an_edited_file_with_them(client, board):
    """The owner's case: the register was loaded without emails; the edited
    file (emails added) imports, though an earlier, different file was
    imported; that earlier upload still imports at most once."""
    first = _upload(
        client,
        _csv(
            "1,100 Fictional Lane,Pat Imaginary,,2019-06-14,",
            "2,102 Fictional Lane,Sam Madeup,,2021-03-02,",
            "2,102 Fictional Lane,Alex Madeup,,2021-03-02,",
        ),
    )
    _import(client, first)
    edited = _upload(
        client,
        _csv(
            "1,100 Fictional Lane,Pat Imaginary,pat.i@example.com,2019-06-14,",
            "2,102 Fictional Lane,Sam Madeup,sam.m@example.com,2021-03-02,",
            "2,102 Fictional Lane,Alex Madeup,,2021-03-02,",
        ),
    )
    page = _check(client, edited)
    assert page.context["counts"]["emails"] == 2
    assert page.context["counts"]["owners"] == 0
    _import(client, edited)
    with system_access("t"):
        emails = dict(Person.objects.values_list("display_name", "email"))
        people = Person.objects.filter(user__isnull=True).count()
    assert emails["Pat Imaginary"] == "pat.i@example.com"
    assert emails["Sam Madeup"] == "sam.m@example.com"
    assert emails["Alex Madeup"] == ""
    assert people == 3  # nobody added twice
    # The byte-identical edited file again: nothing to do.
    again = _upload(
        client,
        _csv(
            "1,100 Fictional Lane,Pat Imaginary,pat.i@example.com,2019-06-14,",
            "2,102 Fictional Lane,Sam Madeup,sam.m@example.com,2021-03-02,",
            "2,102 Fictional Lane,Alex Madeup,,2021-03-02,",
        ),
    )
    assert _check(client, again).context["nothing_to_do"]
    # An upload still imports at most once.
    response = client.post(
        reverse("register_import_run", args=[first.pk]), {"expect": "x"}, follow=True
    )
    assert b"already been imported" in response.content


# --- Conflicts: listed, change nothing -----------------------------------------------------


def _conflicts(page) -> list[tuple[int, str]]:
    return [(c.lot, c.message) for c in page.context["result"].conflicts]


def test_a_home_sold_since_is_a_conflict_and_changes_nothing(client, board):
    """The file still names the former owner: their email is not given to
    the buyer, and the former owner's record is not touched either."""
    lot = LotFactory(number=1, street_address="100 Fictional Lane")
    seller = _owner(lot, "Pat Imaginary", since=900)
    with system_access("t"):
        buyer = Person.objects.create(display_name="Robin Newcomer")
    services.transfer_lot(
        lot,
        new_owners=[buyer],
        transfer_date=days_ago(30),
        actor=SYSTEM,
    )
    record = _upload(
        client,
        _csv(
            "1,100 Fictional Lane,Pat Imaginary,pat.i@example.com,2019-06-14,",
            "5,110 Fictional Lane,Kim Example-Free,,2020-01-01,",
        ),
    )
    page = _check(client, record)
    assert _conflicts(page) == [(1, ri.CONFLICT_OWNERS)]
    assert page.context["result"].emails == []
    assert b"1 conflict to look at" in page.content
    assert b"record the sale as a transfer on the home" in page.content
    assert reverse("lot_detail", args=[lot.pk]).encode() in page.content
    assert b"Already has owners: a conflict to look at" in page.content
    _import(client, record)
    assert _email(buyer) == "" and _email(seller) == ""
    done = _check(client, record)
    assert b"1 conflict:" in done.content
    assert b"record the sale as a transfer" in done.content
    assert b"Kept the portal" in done.content
    record.refresh_from_db()
    assert record.counts["conflict_list"] == [[1, "Owners", ri.CONFLICT_OWNERS, "kept"]]
    assert "@" not in json.dumps(record.counts)


def test_owners_on_the_deed_that_differ_from_the_file_are_a_conflict(client, board):
    lot = LotFactory(number=1, street_address="100 Fictional Lane")
    pat = _owner(lot, "Pat Imaginary")
    _owner(lot, "Lee Imaginary")
    record = _upload(client, _csv(PAT.format("pat.i@example.com")))
    page = _check(client, record)
    assert _conflicts(page) == [(1, ri.CONFLICT_OWNERS)]
    assert page.context["nothing_to_do"]
    assert _email(pat) == ""


def test_a_different_email_already_on_record_is_kept(client, board):
    lot = LotFactory(number=1, street_address="100 Fictional Lane")
    pat = _owner(lot, "Pat Imaginary", "pat.old@example.com")
    record = _upload(client, _csv(PAT.format("pat.new@example.com")))
    page = _check(client, record)
    assert _conflicts(page) == [(1, ri.CONFLICT_RECORDED)]
    assert page.context["result"].conflicts[0].choice
    _import(client, record)
    assert _email(pat) == "pat.old@example.com"


def test_an_owner_who_has_signed_up_keeps_their_email(client, board):
    lot = LotFactory(number=1, street_address="100 Fictional Lane")
    member = make_member(lots=[lot], email="member.own@example.com")
    with system_access("t"):
        person = Person.objects.get(user=member)
        Person.objects.filter(pk=person.pk).update(display_name="Pat Imaginary")
    record = _upload(client, _csv(PAT.format("pat.i@example.com")))
    page = _check(client, record)
    assert _conflicts(page) == [(1, ri.CONFLICT_SIGNED_UP)]
    assert b"This owner has signed up; their email is theirs to change" in page.content
    assert not page.context["result"].conflicts[0].choice
    with system_access("t"):
        assert Person.objects.get(pk=person.pk).email != "pat.i@example.com"


@pytest.mark.parametrize("where", ["person", "contact_method", "login"])
def test_an_email_someone_else_has_is_not_added(client, board, where):
    lot = LotFactory(number=1, street_address="100 Fictional Lane")
    pat = _owner(lot, "Pat Imaginary")
    other = PersonFactory(email="" if where != "person" else "Shared@Example.com")
    if where == "contact_method":
        with system_access("t"):
            ContactMethod.objects.create(
                person=other, kind=ContactMethodKind.EMAIL, value="shared@example.com"
            )
    if where == "login":
        make_member(email="shared@example.com")
    record = _upload(client, _csv(PAT.format("shared@example.com")))
    page = _check(client, record)
    assert _conflicts(page) == [(1, ri.CONFLICT_SOMEONE_ELSE)]
    assert _email(pat) == ""


def test_an_email_the_file_gives_to_two_people_is_not_added(client, board):
    lot1 = LotFactory(number=1, street_address="100 Fictional Lane")
    lot2 = LotFactory(number=2, street_address="102 Fictional Lane")
    pat = _owner(lot1, "Pat Imaginary")
    sam = _owner(lot2, "Sam Madeup")
    record = _upload(
        client,
        _csv(
            "1,100 Fictional Lane,Pat Imaginary,family@example.com,2019-06-14,",
            "2,102 Fictional Lane,Sam Madeup,family@example.com,2019-06-14,",
        ),
    )
    page = _check(client, record)
    assert _conflicts(page) == [(1, ri.CONFLICT_TWO_PEOPLE), (2, ri.CONFLICT_TWO_PEOPLE)]
    assert _email(pat) == "" and _email(sam) == ""


def test_the_same_owner_on_two_homes_gets_their_email_once(client, board):
    """An owner of a home on record and a new home in the file: the email
    is filled in, and the new home's owner is matched to them by it."""
    lot1 = LotFactory(number=1, street_address="100 Fictional Lane")
    pat = _owner(lot1, "Pat Imaginary")
    record = _upload(
        client,
        _csv(
            "1,100 Fictional Lane,Pat Imaginary,pat.i@example.com,2019-06-14,",
            "7,120 Fictional Lane,Pat Imaginary,pat.i@example.com,2020-02-02,",
        ),
    )
    page = _check(client, record)
    assert page.context["counts"]["emails"] == 1
    assert page.context["counts"]["people_matched"] == 1
    _import(client, record)
    assert _email(pat) == "pat.i@example.com"
    with system_access("t"):
        assert Person.objects.filter(email__iexact="pat.i@example.com").count() == 1
        assert Lot.objects.get(number=7).ownerships.get().person_id == pat.pk


def test_the_importers_own_home_is_left_for_another_board_member(client):
    """D65, as the import treats one's own home: a co-owner's missing email
    on the importer's home is left for another board member (noted, audited
    as an own-matter refusal); the other board member's upload fills it."""
    lot = LotFactory(number=1, street_address="100 Fictional Lane")
    importer = make_member(board=True, lots=[lot])
    make_member(board=True)  # a colleague: the D65 guard applies, not the sole member's D177
    with system_access("t"):
        mine = Person.objects.get(user=importer)
    spouse = _owner(lot, "Lee Imaginary")
    client.force_login(importer)
    text = (
        f"1,100 Fictional Lane,{mine.display_name},{mine.email},2019-06-14,joint",
        "1,100 Fictional Lane,Lee Imaginary,lee.i@example.com,2019-06-14,joint",
        "5,110 Fictional Lane,Kim Example-Free,,2020-01-01,",
    )
    record = _upload(client, _csv(*text))
    page = _check(client, record)
    assert page.context["result"].own_emails == [1]
    assert page.context["result"].emails == []
    assert b"its emails are left for another board member" in page.content
    _import(client, record)
    assert _email(spouse) == ""
    with system_access("t"):
        refusal = AuditEvent.objects.get(action="policy.own_matter_refused")
    assert refusal.metadata["area"] == "register"
    assert refusal.metadata["action"] == "fill_email"
    other = make_member(board=True)
    _fresh(client, other)
    record = _upload(client, _csv(*text))
    _import(client, record)
    assert _email(spouse) == "lee.i@example.com"


def test_filling_in_emails_needs_a_fresh_check(client):
    """Release review R-1: the email decides where an invitation goes, so
    the import fills in a missing email only after a fresh passkey or app
    check, exactly as the person page's "Email on record" does. Without one
    nothing is written and the board member is sent to the check."""
    member = make_member(board=True)
    client.force_login(member)  # signed in, no check just now
    lot = LotFactory(number=1, street_address="100 Fictional Lane")
    pat = _owner(lot, "Pat Imaginary")
    record = _upload(client, _csv(PAT.format("pat.i@example.com")))
    page = _check(client, record)
    assert b'data-testid="emails-fresh-note"' in page.content
    response = _import(client, record, follow=False)
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("mfa_reauthenticate"))
    assert _email(pat) == ""
    record.refresh_from_db()
    assert record.imported_at is None
    with system_access("t"):
        assert not AuditEvent.objects.filter(action="register.emails_filled").exists()
    _fresh(client, member)
    response = _import(client, record)
    assert b"Added 1 missing email" in response.content
    assert _email(pat) == "pat.i@example.com"


def test_an_import_with_no_emails_to_add_needs_no_fresh_check(client):
    member = make_member(board=True)
    client.force_login(member)
    record = _upload(client, _csv("5,110 Fictional Lane,Kim Example-Free,,2020-01-01,"))
    response = _import(client, record, follow=False)
    assert response["Location"] == reverse("register_import_detail", args=[record.pk])
    record.refresh_from_db()
    assert record.imported_at is not None


def test_write_refuses_email_fill_ins_without_a_fresh_check(rf):
    """R-1 in the service too: any actor but SYSTEM needs this request's
    fresh check; nothing is written without it."""
    member = make_member(board=True)
    lot = LotFactory(number=1, street_address="100 Fictional Lane")
    pat = _owner(lot, "Pat Imaginary")
    data = (HEADER + "\n" + PAT.format("pat.i@example.com") + "\n").encode()
    result = ri.check(ri.read(data, "csv"), actor=member)
    assert len(result.emails) == 1
    stale = rf.post("/")
    stale.user = member
    stale.session = {}
    for request in (None, stale, _fresh_request(rf, make_member(board=True))):
        with pytest.raises(ri.RegisterError, match="passkey or authenticator app"):
            ri.write(result, actor=member, request=request)
        assert _email(pat) == ""
    ri.write(result, actor=member, request=_fresh_request(rf, member))
    assert _email(pat) == "pat.i@example.com"


def test_a_household_members_email_is_left_for_another_board_member(client):
    """Release review R-2: an owner on another home who shares a home with
    the importer (co-owners of lot 30) has their email recorded by another
    board member, as on the person page (D65): noted on the check and done
    pages, audited as an own-matter refusal, not filled in."""
    ours = LotFactory(number=30, street_address="130 Fictional Lane")
    theirs = LotFactory(number=12, street_address="112 Fictional Lane")
    importer = make_member(board=True, lots=[ours])
    make_member(board=True)  # two board members: not the sole board member (D177)
    lee = _owner(ours, "Lee Imaginary")
    services.record_ownership(person=lee, lot=theirs, start_date=days_ago(300), actor=SYSTEM)
    _fresh(client, importer)
    text = ("12,112 Fictional Lane,Lee Imaginary,lee.i@example.com,2019-06-14,",)
    record = _upload(client, _csv(*text))
    page = _check(client, record)
    result = page.context["result"]
    assert result.emails == [] and result.own_emails == []
    assert result.household_emails == [12]
    assert b'data-testid="emails-household"' in page.content
    assert b"shares a home with you: their email is left for another board member" in page.content
    assert b"Shares a home with you: email left for another board member" in page.content
    _import(client, record)
    assert _email(lee) == ""
    with system_access("t"):
        refusal = AuditEvent.objects.get(action="policy.own_matter_refused")
    assert refusal.metadata["area"] == "register"
    assert refusal.metadata["action"] == "fill_email"
    record.refresh_from_db()
    assert record.counts["emails_household"] == 1
    done = _check(client, record)
    assert b'data-testid="emails-household"' in done.content
    other = make_member(board=True)
    _fresh(client, other)
    record = _upload(client, _csv(*text))
    assert _check(client, record).context["result"].household_emails == []
    _import(client, record)
    assert _email(lee) == "lee.i@example.com"


def test_the_command_fills_in_emails_too(tmp_path):
    lot = LotFactory(number=1, street_address="100 Fictional Lane")
    pat = _owner(lot, "Pat Imaginary")
    path = tmp_path / "register.csv"
    path.write_text(HEADER + "\n1,100 Fictional Lane,Pat Imaginary,pat.i@example.com,2019-06-14,\n")
    call_command("import_register", str(path), "--commit", stdout=StringIO())
    assert _email(pat) == "pat.i@example.com"
    with system_access("t"):
        assert AuditEvent.objects.get(action="register.emails_filled").metadata == {"emails": 1}


def test_a_change_between_check_and_import_is_checked_again(client, board):
    """The email was recorded on the person's page after the check: the
    figures changed, so nothing is written until checked again."""
    lot = LotFactory(number=1, street_address="100 Fictional Lane")
    pat = _owner(lot, "Pat Imaginary")
    record = _upload(client, _csv(PAT.format("pat.i@example.com")))
    expect = _check(client, record).context["fingerprint"]
    services.set_email_by_board(pat, "pat.typed@example.com", actor=SYSTEM)
    response = client.post(
        reverse("register_import_run", args=[record.pk]), {"expect": expect}, follow=True
    )
    assert b"changed since it was checked" in response.content
    assert _email(pat) == "pat.typed@example.com"


def test_the_fill_in_rechecks_under_the_lock():
    lot = LotFactory(number=1)
    pat = _owner(lot, "Pat Imaginary")
    make_member(email="taken@example.com")
    assert not services.fill_email_from_register(pat.pk, "taken@example.com")
    assert services.fill_email_from_register(pat.pk, "Pat.I@example.com")
    assert _email(pat) == "pat.i@example.com"
    assert not services.fill_email_from_register(pat.pk, "other@example.com")


def test_template_notes_say_what_a_reupload_does():
    notes = " ".join(ri.INSTRUCTION_NOTES)
    assert "fills in a missing email" in notes
    assert "left alone" not in notes


# --- The board's "Email on record" box ------------------------------------------------------


def _post_email(client, person, email):
    return client.post(reverse("person_email", args=[person.pk]), {"email": email})


def test_the_board_sets_the_email_of_someone_not_signed_up(client, board):
    lot = LotFactory()
    pat = _owner(lot, "Pat Imaginary")
    page = client.get(reverse("person_detail", args=[pat.pk]))
    assert b'data-testid="person-email-save"' in page.content
    response = _post_email(client, pat, "  Pat.I@Example.com ")
    assert response.status_code == 302
    assert response["Location"].endswith("#email")
    assert _email(pat) == "pat.i@example.com"
    with system_access("t"):
        event = AuditEvent.objects.get(action="person.email_set_by_board")
    assert event.metadata == {
        "person_id": pat.pk,
        "replaced": False,
        "invitations_cancelled": 0,
        "email_choice_reset": False,
    }
    assert event.actor_id == board.pk
    _no_personal_data(event)


def test_without_a_fresh_check_the_board_is_asked_first(client):
    """The 0.59.0 contact-change rule (coordinator, 2026-12-07): the email
    decides where an invitation goes, so saving it asks for a fresh passkey
    or app check; refused and audited without one, then finished."""
    member = make_member(board=True)
    client.force_login(member)  # signed in, no check just now
    pat = _owner(LotFactory(), "Pat Imaginary")
    response = _post_email(client, pat, "pat.i@example.com")
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("mfa_reauthenticate"))
    assert _email(pat) == ""
    with system_access("t"):
        refused = AuditEvent.objects.get(action="contact.staff_change_refused")
        assert not AuditEvent.objects.filter(action="person.email_set_by_board").exists()
    assert refused.metadata == {"person_id": pat.pk, "reason": "not_fresh"}
    with pytest.raises(services.StaffFreshCheckNeeded):
        services.set_email_by_board(pat, "pat.i@example.com", actor=member)
    _fresh(client, member)
    _post_email(client, pat, "pat.i@example.com")
    assert _email(pat) == "pat.i@example.com"


def test_an_invalid_email_is_refused(client, board):
    pat = _owner(LotFactory(), "Pat Imaginary")
    _post_email(client, pat, "not-an-email")
    assert _email(pat) == ""
    with pytest.raises(services.CommunityError):
        services.set_email_by_board(pat, "x@", actor=board)


@pytest.mark.parametrize("where", ["person", "contact_method", "login"])
def test_an_email_someone_else_has_is_refused(client, board, where):
    pat = _owner(LotFactory(), "Pat Imaginary")
    if where == "person":
        PersonFactory(email="shared@example.com")
    elif where == "contact_method":
        other = PersonFactory(email="")
        with system_access("t"):
            ContactMethod.objects.create(
                person=other, kind=ContactMethodKind.EMAIL, value="SHARED@example.com"
            )
    else:
        make_member(email="shared@example.com")
    response = _post_email(client, pat, "shared@example.com")
    assert response.status_code == 302
    assert _email(pat) == ""
    with system_access("t"):
        assert not AuditEvent.objects.filter(action="person.email_set_by_board").exists()


def test_their_own_contact_method_is_not_someone_else(client, board):
    pat = _owner(LotFactory(), "Pat Imaginary")
    with system_access("t"):
        ContactMethod.objects.create(
            person=pat, kind=ContactMethodKind.EMAIL, value="pat@example.com"
        )
    _post_email(client, pat, "pat@example.com")
    assert _email(pat) == "pat@example.com"


def test_once_signed_up_the_email_is_theirs(client, board):
    lot = LotFactory()
    member = make_member(lots=[lot], email="member.own@example.com")
    with system_access("t"):
        person = Person.objects.get(user=member)
    page = client.get(reverse("person_detail", args=[person.pk]))
    assert b'data-testid="person-email-locked"' in page.content
    assert services.SIGNED_UP_EMAIL.encode() in page.content
    assert b'data-testid="person-email-save"' not in page.content
    _post_email(client, person, "redirected@example.com")
    with system_access("t"):
        assert Person.objects.get(pk=person.pk).email == person.email
    with pytest.raises(services.CommunityError, match="signed up"):
        services.set_email_by_board(person, "redirected@example.com", actor=board)


def test_a_board_member_cannot_set_their_own_email(client, board):
    with system_access("t"):
        mine = Person.objects.get(user=board)
    with pytest.raises(services.CommunityError, match="My profile"):
        services.set_email_by_board(mine, "mine.new@example.com", actor=board)
    with system_access("t"):
        assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()


def test_a_household_member_is_left_for_another_board_member(client):
    lot = LotFactory()
    me = make_member(board=True, lots=[lot])
    spouse = _owner(lot, "Lee Imaginary")
    client.force_login(me)
    page = client.get(reverse("person_detail", args=[spouse.pk]))
    assert b"another board member records their email" in page.content
    assert b'data-testid="person-email-save"' not in page.content
    _post_email(client, spouse, "lee.i@example.com")
    assert _email(spouse) == ""
    with system_access("t"):
        refusal = AuditEvent.objects.get(action="policy.own_matter_refused")
    assert refusal.metadata["area"] == "person"
    other = make_member(board=True)
    _fresh(client, other)
    _post_email(client, spouse, "lee.i@example.com")
    assert _email(spouse) == "lee.i@example.com"


@pytest.mark.parametrize("who", ["manager", "owner", "sysadmin", "arc"])
def test_only_the_board_sets_an_email(client, who):
    lot_a, lot_b = LotFactory(), LotFactory()
    target = _owner(lot_b, "Pat Imaginary")
    roles = {"manager": [Role.MANAGER], "sysadmin": [Role.SYSADMIN], "arc": [Role.ARC_REVIEWER]}
    user = make_member(lots=[lot_a] if who == "owner" else [], roles=roles.get(who, []))
    client.force_login(user)
    response = _post_email(client, target, "pat.i@example.com")
    assert response.status_code in (403, 404)
    assert _email(target) == ""
    with pytest.raises(Exception):  # noqa: B017 - PermissionDenied or CommunityError
        services.set_email_by_board(target, "pat.i@example.com", actor=user)
    assert _email(target) == ""


def test_an_owner_cannot_set_a_co_owners_email(client):
    """Cross-owner and even same-home: an owner never reaches the board's form."""
    lot = LotFactory()
    owner = make_member(lots=[lot])
    co_owner = _owner(lot, "Lee Imaginary")
    client.force_login(owner)
    assert _post_email(client, co_owner, "lee.i@example.com").status_code in (403, 404)
    assert client.get(reverse("person_detail", args=[co_owner.pk])).status_code in (403, 404)
    assert _email(co_owner) == ""


def test_a_new_email_cancels_the_invitation_sent_to_the_old_one(client, board):
    pat = _owner(LotFactory(), "Pat Imaginary", "pat.old@example.com")
    invitation = account_services.create_invitation(person=pat, actor=SYSTEM, send_email=False)
    with system_access("t"):
        Invitation.objects.filter(pk=invitation.pk).update(
            token_hash=account_services.token_hash("old-link-token")
        )
    assert account_services.find_open_invitation("old-link-token") is not None
    page = client.get(reverse("person_detail", args=[pat.pk]))
    assert b"stops the invitation already sent from working" in page.content
    response = _post_email(client, pat, "pat.new@example.com")
    assert response.status_code == 302
    assert account_services.find_open_invitation("old-link-token") is None
    with system_access("t"):
        invitation.refresh_from_db()
        event = AuditEvent.objects.get(action="person.email_set_by_board")
        revoked = AuditEvent.objects.get(action="invite.revoked")
    assert invitation.revoked_at is not None and invitation.token_hash == ""  # nosec B105 - a cleared hash
    assert event.metadata == {
        "person_id": pat.pk,
        "replaced": True,
        "invitations_cancelled": 1,
        "email_choice_reset": False,
    }
    assert revoked.metadata == {"person_id": pat.pk, "reason": "email_changed"}
    _no_personal_data(event)
    # A new invitation goes to the new address.
    with system_access("t"):
        pat.refresh_from_db()
    again = account_services.create_invitation(person=pat, actor=board, send_email=False)
    assert again.email == "pat.new@example.com"


def test_the_same_email_again_changes_nothing(rf, board):
    pat = _owner(LotFactory(), "Pat Imaginary", "pat@example.com")
    invitation = account_services.create_invitation(person=pat, actor=SYSTEM, send_email=False)
    request = _fresh_request(rf, board)
    assert services.set_email_by_board(pat, "PAT@example.com", actor=board, request=request) == {
        "changed": False,
        "invitations_cancelled": 0,
        "email_choice_reset": False,
    }
    with system_access("t"):
        invitation.refresh_from_db()
        assert invitation.revoked_at is None
        assert not AuditEvent.objects.filter(action="person.email_set_by_board").exists()


def test_the_ownership_transfer_and_the_email_box(client, board):
    """A buyer recorded by a transfer with no email gets one from the box;
    the seller (no login) keeps their record as it was."""
    lot = LotFactory(number=1)
    seller = _owner(lot, "Pat Imaginary", "pat@example.com", since=900)
    with system_access("t"):
        buyer = Person.objects.create(display_name="Robin Newcomer")
    services.transfer_lot(
        lot,
        new_owners=[buyer],
        transfer_date=days_ago(10),
        actor=SYSTEM,
    )
    _post_email(client, buyer, "robin@example.com")
    assert _email(buyer) == "robin@example.com"
    assert _email(seller) == "pat@example.com"
    # The seller's address is not free for the buyer.
    _post_email(client, buyer, "pat@example.com")
    assert _email(buyer) == "robin@example.com"


def test_invitations_page_links_no_email_rows_to_the_persons_page(client, board):
    pat = _owner(LotFactory(), "Pat Imaginary")
    page = client.get(reverse("rollout"))
    target = reverse("person_detail", args=[pat.pk]) + "#email"
    assert f'href="{target}" data-testid="no-email-link"'.encode() in page.content
