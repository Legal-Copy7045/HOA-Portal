"""One delivery choice per person (D183, owner 2026-12-08: "One setting for
communications, if they select email, they get email for everything") and
"Same as my home's address" for every current home (0.86.0). Synthetic data."""

import importlib

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services
from community.models import Account, ContactProfile, Person
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger.statement_email import recipients

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


def _profile(user_or_person):
    person = user_or_person if isinstance(user_or_person, Person) else _person(user_or_person)
    return ContactProfile.objects.unscoped("t").filter(person=person).first()


def _account(lot):
    with system_access("t"):
        return Account.objects.get(lot=lot, closed_on__isnull=True)


def _emailed(lot) -> set[str]:
    return {r.email for r in recipients(_account(lot))}


def _paper_people(lot) -> set[int]:
    return {p for g in services.paper_statement_groups(lot_ids=[lot.pk]) for p in g["people"]}


def _paper_on():
    """Paper statements are always on since 0.88.0; only how often is set."""
    services.set_rule(
        key="statements.paper_frequency", value="monthly", citation="Board policy 1", actor=SYSTEM
    )


def _contact(kind, lot):
    user = make_member()
    services.add_account_contact(_account(lot), person=_person(user), kind=kind, actor=SYSTEM)
    return user


# --- The rule -------------------------------------------------------------------------------


def test_delivery_choice_reads_email_post_or_never_answered():
    owner = make_member(lots=[LotFactory()])
    assert services.delivery_choice(None) == ""
    assert services.delivery_choice(ContactProfile(person=_person(owner))) == ""
    services.record_notice_choice(user=owner, consent=True)
    assert services.delivery_choice(_profile(owner)) == "email"
    services.record_notice_choice(user=owner, consent=False)
    assert services.delivery_choice(_profile(owner)) == "post"


def test_email_means_email_for_everything_and_mail_means_paper_for_everything():
    _paper_on()
    lot = LotFactory()
    owner = make_member(lots=[lot])
    person = _person(owner)
    services.record_notice_choice(user=owner, consent=True)
    # Email: the notice, the statement email, no paper statement.
    assert owner.email in services.notice_addresses(person.pk)
    assert owner.email in _emailed(lot) and person.pk not in _paper_people(lot)
    services.record_notice_choice(user=owner, consent=False)
    # Mail: no notice email, no statement email, the paper statement.
    assert services.notice_addresses(person.pk) == []
    assert owner.email not in _emailed(lot) and person.pk in _paper_people(lot)


def test_never_answered_everything_by_mail_statements_included():
    """Owner 2026-12-08 (0.88.0): "If the HO hasn't opted into email, then we
    should mail everything, including statements" (D42's statement email
    until they answer is gone)."""
    lot = LotFactory()
    owner = make_member(lots=[lot])
    nologin = PersonFactory(display_name="Nia Nologin")
    services.record_ownership(person=nologin, lot=lot, start_date=days_ago(100), actor=SYSTEM)
    # The login who never answered: notices and the statement by mail.
    assert services.notice_addresses(_person(owner).pk) == []
    assert owner.email not in _emailed(lot) and _person(owner).pk in _paper_people(lot)
    # No login: paper, whatever the choice.
    assert nologin.pk in _paper_people(lot)


def test_household_member_choice_covers_only_their_statement_email():
    _paper_on()
    lot = LotFactory()
    make_member(lots=[lot])
    member = _contact("authorized", lot)
    assert member.email not in _emailed(lot)  # never answered: no email (0.88.0)
    services.record_notice_choice(user=member, consent=False)
    assert member.email not in _emailed(lot)
    # Household members never get paper statements or official notices.
    assert _person(member).pk not in _paper_people(lot)
    services.record_notice_choice(user=member, consent=True)
    assert member.email in _emailed(lot)


# --- My profile ----------------------------------------------------------------------------


def test_my_profile_shows_one_choice_and_saves_it_with_audit(client):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    page = client.get(reverse("my_profile")).content.decode()
    assert 'data-testid="delivery-choice"' in page
    assert "Notices, statements and letters" in page
    assert 'name="statement_emails"' not in page and 'name="statement_paper"' not in page
    assert "Also mail me a paper statement" not in page
    client.post(reverse("my_profile"), {"section": "notices", "choice": "email"})
    profile = _profile(owner)
    assert profile.electronic_notice_consent and profile.consent_changed_at
    assert profile.notice_consent_version == "2026-12-08"
    event = AuditEvent.objects.filter(action="profile.updated").latest("id")
    assert event.metadata["notice_consent"] is True
    assert event.metadata["notice_consent_version"] == "2026-12-08"
    assert "@" not in str(event.metadata)


def test_a_household_member_may_choose_and_a_tenant_may_not(client):
    lot = LotFactory()
    make_member(lots=[lot])
    member = _contact("authorized", lot)
    client.force_login(member)
    page = client.get(reverse("my_profile")).content.decode()
    assert 'data-testid="delivery-choice"' in page and 'name="choice"' in page
    client.post(reverse("my_profile"), {"section": "notices", "choice": "post"})
    assert services.delivery_choice(_profile(member)) == "post"
    tenant = _contact("tenant", lot)
    client.force_login(tenant)
    page = client.get(reverse("my_profile")).content.decode()
    assert 'data-testid="delivery-choice"' not in page
    client.post(reverse("my_profile"), {"section": "notices", "choice": "email"})
    assert services.delivery_choice(_profile(tenant)) == ""


def test_one_owner_never_changes_another_owners_choice(client):
    _paper_on()
    lot = LotFactory()
    alice = make_member(lots=[lot])
    bob = make_member(lots=[lot])
    services.record_notice_choice(user=bob, consent=False)
    client.force_login(alice)
    client.post(reverse("my_profile"), {"section": "notices", "choice": "email"})
    assert services.delivery_choice(_profile(alice)) == "email"
    assert services.delivery_choice(_profile(bob)) == "post"
    # Bob still gets his statement on paper, Alice by email; nobody both.
    assert alice.email in _emailed(lot) and bob.email not in _emailed(lot)
    assert _paper_people(lot) == {_person(bob).pk}


def test_the_boards_person_page_shows_the_choice_and_offers_no_way_to_change_it(client):
    owner = make_member(lots=[LotFactory()])
    services.record_notice_choice(user=owner, consent=False)
    board = make_member(board=True)
    client.force_login(board)
    page = client.get(reverse("person_detail", args=[_person(owner).pk])).content.decode()
    assert 'data-testid="person-delivery"' in page
    assert "Notices, statements and letters:</strong> by mail" in page
    assert 'name="choice"' not in page
    # An owner cannot open another person's page.
    client.force_login(make_member(lots=[LotFactory()]))
    response = client.get(reverse("person_detail", args=[_person(owner).pk]))
    assert response.status_code in (403, 404)


def test_ownership_transfer_the_buyer_starts_unanswered_and_the_seller_gets_no_paper():
    lot = LotFactory()
    seller = make_member(lots=[lot])
    services.record_notice_choice(user=seller, consent=False)
    buyer = make_member()
    services.transfer_lot(lot=lot, new_owners=[_person(buyer)], transfer_date=TODAY, actor=SYSTEM)
    assert _person(seller).pk not in _paper_people(lot)
    assert services.delivery_choice(_profile(buyer)) == ""
    assert services.notice_addresses(_person(buyer).pk) == []  # notices by mail until they answer


# --- The data migration ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("old", "expected"),  # old = (consent, answered, statement_emails, statement_paper, owner)
    [
        # Paper for either wins: "Also mail me a paper statement".
        ((True, True, True, True, True), "post"),
        # Unticked statement email while notices came by mail: the statement came on paper.
        ((False, False, False, False, True), "post"),
        ((False, True, False, False, True), None),
        # Email notices and only the statement email unticked: email (as agreed).
        ((True, True, False, False, True), None),
        # Mail notices, statement email kept: stays mail.
        ((False, True, True, False, True), None),
        # Never answered and nothing changed: unchanged.
        ((False, False, True, False, True), None),
        # Not an owner today: an unticked statement email becomes mail...
        ((False, False, False, False, False), "post"),
        # ...and an old mail answer with the statement email kept is cleared.
        ((False, True, True, False, False), "clear"),
        ((True, True, True, False, False), None),
    ],
)
def test_the_migration_keeps_paper_where_the_old_choices_disagree(old, expected):
    migration = importlib.import_module("community.migrations.0046_one_delivery_choice")
    consent, answered, emails, paper, owner = old
    got = migration.decide(
        consent=consent,
        answered=answered,
        statement_emails=emails,
        statement_paper=paper,
        owner=owner,
    )
    assert got == expected


def test_the_migration_never_moves_anyone_from_mail_to_email():
    migration = importlib.import_module("community.migrations.0046_one_delivery_choice")
    for consent in (False, True):
        for answered in (False, True):
            for emails in (False, True):
                for paper in (False, True):
                    for owner in (False, True):
                        got = migration.decide(
                            consent=consent,
                            answered=answered,
                            statement_emails=emails,
                            statement_paper=paper,
                            owner=owner,
                        )
                        assert got in (None, "post", "clear")
                        if got == "clear":
                            assert not consent and not owner


# --- Register download and upload -----------------------------------------------------------


def test_the_register_download_shows_the_choice_and_an_upload_never_changes_it():
    from community import register_import as ri

    board = make_member(board=True)
    lot = LotFactory(number=71, street_address="71 Fictional Lane")
    owner = make_member(lots=[lot])
    services.record_notice_choice(user=owner, consent=False)
    rows = ri.export_rows(actor=board)
    column = ri.ALL_COLUMNS.index("delivery")
    [row] = [r for r in rows if r[0] == "71"]
    assert row[column] == "post"
    # Unedited: nothing differs.
    sheet = ri.read_csv(ri.export_csv(rows))
    assert not [c for c in ri.check(sheet, actor=board).conflicts if c.field == "delivery"]
    # Edited to email: a difference to look at, never choosable, nothing changed.
    row[column] = "email"
    result = ri.check(ri.read_csv(ri.export_csv(rows)), actor=board)
    [conflict] = [c for c in result.conflicts if c.field == "delivery"]
    assert conflict.choice is False and conflict.portal == "post" and conflict.file == "email"
    assert services.delivery_choice(_profile(owner)) == "post"


def test_the_register_refuses_an_unknown_delivery_word():
    from community import register_import as ri

    header = ",".join(ri.ALL_COLUMNS)
    cells = ["5", "5 Fictional Lane", "Dee Delivery", "", "2020-01-02", "sole"]
    cells += [""] * (len(ri.ALL_COLUMNS) - len(cells) - 1) + ["fax"]
    sheet = ri.read_csv((header + "\n" + ",".join(cells) + "\n").encode())
    _lots, problems = ri.validate(sheet)
    assert any(p.column == "delivery" for p in problems)


# --- Same as my home's address, every current home ----------------------------------------


def _where_choices(client) -> list[str]:
    import re

    page = client.get(reverse("my_profile")).content.decode()
    section = page[page.index('id="mailing"') :]
    return re.findall(r'name="where" value="([^"]+)"', section)


def test_one_home_has_one_same_as_my_home_option(client):
    owner = make_member(lots=[LotFactory(street_address="3 Fictional Lane")])
    client.force_login(owner)
    assert _where_choices(client) == ["home", "other"]
    client.post(reverse("my_profile"), {"section": "mailing", "where": "home", "state": "PA"})
    profile = _profile(owner)
    assert profile.mail_to_home is True and profile.mail_lot_id is None


def test_two_homes_each_offered_and_the_pick_is_where_post_goes(client):
    first = LotFactory(number=81, street_address="81 Fictional Lane")
    second = LotFactory(number=82, street_address="82 Fictional Lane")
    owner = make_member(lots=[first, second])
    client.force_login(owner)
    page = client.get(reverse("my_profile")).content.decode()
    assert "81 Fictional Lane" in page and "82 Fictional Lane" in page
    assert _where_choices(client) == [f"home-{first.pk}", f"home-{second.pk}", "other"]
    client.post(
        reverse("my_profile"),
        {"section": "mailing", "where": f"home-{second.pk}", "state": "PA"},
    )
    profile = _profile(owner)
    assert profile.mail_to_home is True and profile.mail_lot_id == second.pk
    person = _person(owner)
    # Every letter, about either home, goes to the home they picked.
    for lot in (first, second):
        address, source = services.postal_address(person, lot)
        assert address.startswith("82 Fictional Lane") and source == "home"
    event = AuditEvent.objects.filter(action="profile.updated").latest("id")
    assert event.metadata["mailing"] == "home" and "Fictional" not in str(event.metadata)


def test_a_former_owner_home_is_not_offered_and_cannot_be_picked(client):
    sold = LotFactory(number=91, street_address="91 Fictional Lane")
    kept = LotFactory(number=92, street_address="92 Fictional Lane")
    other = LotFactory(number=93, street_address="93 Fictional Lane")
    owner = make_member(lots=[sold, kept])
    services.transfer_lot(lot=sold, new_owners=[PersonFactory()], transfer_date=TODAY, actor=SYSTEM)
    client.force_login(owner)
    assert _where_choices(client) == ["home", "other"]
    page = client.get(reverse("my_profile")).content.decode()
    assert "92 Fictional Lane" in page and "91 Fictional Lane" not in page
    # Someone else's home (or the sold one) is refused by the service.
    for lot in (sold, other):
        with pytest.raises(services.CommunityError):
            services.set_mailing_address(user=owner, to_home=True, home=lot)


def test_a_picked_home_that_is_later_sold_falls_back_to_the_letters_own_home():
    first = LotFactory(number=61, street_address="61 Fictional Lane")
    second = LotFactory(number=62, street_address="62 Fictional Lane")
    owner = make_member(lots=[first, second])
    services.set_mailing_address(user=owner, to_home=True, home=second)
    services.transfer_lot(
        lot=second, new_owners=[PersonFactory()], transfer_date=TODAY, actor=SYSTEM
    )
    address, _source = services.postal_address(_person(owner), first)
    assert address.startswith("61 Fictional Lane")


def test_a_household_member_is_offered_their_household_home(client):
    lot = LotFactory(number=55, street_address="55 Fictional Lane")
    make_member(lots=[lot])
    member = _contact("authorized", lot)
    client.force_login(member)
    page = client.get(reverse("my_profile")).content.decode()
    assert _where_choices(client) == ["home", "other"]
    assert "(55 Fictional Lane" in page
    client.post(reverse("my_profile"), {"section": "mailing", "where": "home", "state": "PA"})
    address, source = services.postal_address(_person(member))
    assert address.startswith("55 Fictional Lane") and source == "home"


# --- Owner 2026-12-08 (0.88.0): without email consent, statements come by mail ----------


@pytest.mark.parametrize("frequency", ["monthly", "quarterly", "off"])
def test_mail_choosers_get_paper_statements_whatever_the_setting(client, frequency):
    """0.86.0 kept the statement email for a mail chooser while paper
    statements were off; 0.88.0 reverses it: mail means paper, always. A
    stored "off" (from before 0.88.0) reads as monthly."""
    from comms import paper_statements

    with system_access("t"):
        from community.models import GoverningRule

        GoverningRule.objects.update_or_create(
            key="statements.paper_frequency", defaults={"value": frequency}
        )
    assert paper_statements.frequency() == ("quarterly" if frequency == "quarterly" else "monthly")
    assert paper_statements.current() is not None
    lot = LotFactory()
    owner = make_member(lots=[lot])
    services.record_notice_choice(user=owner, consent=False)
    person = _person(owner)
    assert owner.email not in _emailed(lot) and person.pk in _paper_people(lot)
    assert services.notice_addresses(person.pk) == []  # notices by mail
    client.force_login(owner)
    page = client.get(reverse("my_profile")).content.decode()
    assert "keep emailing" not in page and 'data-testid="statement-email-until-paper"' not in page


def test_email_choosers_get_the_statement_email_and_no_paper(client):
    lot = LotFactory()
    owner = make_member(lots=[lot])
    services.record_notice_choice(user=owner, consent=True)
    assert owner.email in _emailed(lot) and _person(owner).pk not in _paper_people(lot)
    client.force_login(owner)
    page = client.get(reverse("my_profile")).content.decode()
    assert 'data-testid="statement-email-until-paper"' not in page


def test_my_profile_says_unanswered_means_everything_by_mail(client):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    page = client.get(reverse("my_profile")).content.decode()
    assert 'data-testid="not-chosen"' in page
    assert "everything comes by mail, your statements included" in page


# --- Owner 2026-12-08: a choice made before owning a home does not carry over -----------


def test_becoming_an_owner_resets_a_choice_made_as_a_household_member():
    home = LotFactory()
    make_member(lots=[home])
    member = _contact("authorized", home)
    services.record_notice_choice(user=member, consent=True)
    person = _person(member)
    services.record_ownership(person=person, lot=LotFactory(), start_date=days_ago(1), actor=SYSTEM)
    profile = _profile(person)
    assert services.delivery_choice(profile) == "" and profile.delivery_reset_at
    assert services.notice_addresses(person.pk) == []  # notices by mail until they choose
    event = AuditEvent.objects.get(action="profile.delivery_reset")
    assert event.metadata == {"person_id": person.pk, "had": "email"}
    # Answering again clears the mark.
    services.record_notice_choice(user=member, consent=True)
    assert _profile(person).delivery_reset_at is None


def test_an_owner_buying_another_home_keeps_their_choice():
    owner = make_member(lots=[LotFactory()])
    services.record_notice_choice(user=owner, consent=True)
    services.record_ownership(
        person=_person(owner), lot=LotFactory(), start_date=days_ago(1), actor=SYSTEM
    )
    assert services.delivery_choice(_profile(owner)) == "email"
    assert not AuditEvent.objects.filter(action="profile.delivery_reset").exists()


def test_a_transfer_to_a_contact_resets_their_choice_and_they_are_asked_at_sign_in(client):
    lot = LotFactory()
    make_member(lots=[lot])
    contact = _contact("view_only", lot)
    services.record_notice_choice(user=contact, consent=False)
    services.transfer_lot(lot=lot, new_owners=[_person(contact)], transfer_date=TODAY, actor=SYSTEM)
    # A mail choice stays mail meanwhile (release review B7); they are asked again.
    assert services.delivery_choice(_profile(contact)) == "post"
    assert _profile(contact).delivery_reset_at is not None
    # Asked once at the next sign-in, then never forced again.
    client.force_login(contact)
    response = client.get(reverse("home"))
    assert response.status_code == 302 and response["Location"] == reverse("notice_choice")
    assert client.get(reverse("home")).status_code == 200
    # Getting started's step is open again.
    from community import checklist

    steps = {s.key: s for s in checklist.steps(contact, None)}
    assert steps["notices"].done is False


def test_every_ownership_is_recorded_through_the_one_service_that_resets():
    """The reset sits in ``record_ownership``; deeds, transfers, approved
    add-owner requests and the register import all call it."""
    import pathlib
    import re

    root = pathlib.Path(__file__).resolve().parents[2]
    found = []
    for path in root.rglob("*.py"):
        rel = path.relative_to(root).as_posix()
        if rel.startswith((".venv/", "regression/")) or "/tests/" in rel or "/migrations/" in rel:
            continue
        if re.search(r"Ownership\.objects\.(create|bulk_create)\(", path.read_text()):
            found.append(rel)
    assert found == ["community/services.py"]


# --- Owner 2026-12-08: a rename that looks like another person ------------------------


@pytest.mark.parametrize(
    ("old", "new", "different"),
    [
        ("Jon Smith", "John Smith", False),  # a spelling fix
        ("Jane Doe", "Jane Roe", False),  # a married last name
        ("Katherine Doe", "Catherine Doe", False),
        ("Jane Doe", "Mark Twain", True),  # a different person
        ("Jane Doe", "Jane", False),
    ],
)
def test_the_similarity_rule(old, new, different):
    from community import name_changes

    person = PersonFactory(display_name=old)
    assert name_changes.looks_like_another_person(person, new) is different


def test_the_name_of_another_person_in_the_portal_looks_like_them():
    from community import name_changes

    PersonFactory(display_name="Jane Smith")
    person = PersonFactory(display_name="Jane Doe")
    # Same first name, so a married name, but another person already has it.
    assert name_changes.looks_like_another_person(person, "Jane Smith") is True


def _post_rename(client, name, **extra):
    return client.post(
        reverse("my_name_change"),
        {"display_name": name, "legal_name": "", "reason": "New owner", **extra},
    )


def _changes(ownership):
    from community.models import AccountChangeRequest

    return list(AccountChangeRequest.objects.unscoped("t").filter(ownership=ownership))


def _own(name="Jane Doe"):
    """An owner on the deed named ``name`` with a co-owner (0.88.0: each asks
    for their own name only)."""
    lot = LotFactory()
    owner = make_member(lots=[lot])
    with system_access("t"):
        Person.objects.filter(user=owner).update(display_name=name)
        from community.models import Ownership

        ownership = Ownership.objects.active().get(person__user=owner, lot=lot)
    services.record_ownership(
        person=PersonFactory(display_name="Chris Coowner"),
        lot=lot,
        start_date=days_ago(100),
        actor=SYSTEM,
    )
    return lot, owner, ownership


def test_a_different_name_asks_are_you_trying_to_change_ownership(client):
    _lot, owner, ownership = _own()
    client.force_login(owner)
    page = _post_rename(client, "Mark Twain").content.decode()
    assert "Are you trying to change ownership?" in page
    assert "Yes, the home is being sold" in page
    assert "Yes, an owner joins or leaves the deed" in page
    assert "No, it&#x27;s my name" in page or "No, it's my name" in page
    assert _changes(ownership) == []  # nothing sent yet


def test_yes_opens_the_deed_change_request_for_that_home_prefilled(client):
    _lot, owner, ownership = _own()
    client.force_login(owner)
    response = _post_rename(client, "Mark Twain", different="deed")
    assert response.status_code == 302
    assert response["Location"] == reverse("my_lot") + f"#deed-change-{ownership.account_id}"
    assert _changes(ownership) == []
    page = client.get(reverse("my_lot")).content.decode()
    assert 'data-testid="ownership-change-prefilled"' in page
    assert 'value="Mark Twain"' in page
    event = AuditEvent.objects.get(action="account.rename_prompted")
    assert event.metadata == {"choice": "deed"} and "Twain" not in str(event.metadata)
    # The prefill is used once.
    page = client.get(reverse("my_lot")).content.decode()
    assert 'data-testid="ownership-change-prefilled"' not in page


def test_no_sends_the_rename_flagged_for_the_board(client):
    lot, owner, ownership = _own()
    client.force_login(owner)
    response = _post_rename(client, "Mark Twain", different="same")
    assert response.status_code == 302
    [change] = _changes(ownership)
    assert change.action == "rename_owner" and change.name_looks_different is True
    assert AuditEvent.objects.filter(
        action="account.rename_prompted", metadata__choice="rename"
    ).exists()
    requested = AuditEvent.objects.filter(action="account.change_requested").latest("id")
    assert requested.metadata["name_looks_different"] is True
    board = make_member(board=True)
    client.force_login(board)
    page = client.get(reverse("lot_detail", args=[lot.pk])).content.decode()
    assert 'data-testid="name-looks-different"' in page
    assert "Name looks like a different person" in page


def test_a_spelling_fix_goes_straight_to_the_board_unflagged(client):
    lot, owner, ownership = _own("Jon Smith")
    client.force_login(owner)
    response = _post_rename(client, "John Smith")
    assert response.status_code == 302
    [change] = _changes(ownership)
    assert change.name_looks_different is False
    board = make_member(board=True)
    client.force_login(board)
    page = client.get(reverse("lot_detail", args=[lot.pk])).content.decode()
    assert 'data-testid="name-looks-different"' not in page


def test_nobody_starts_an_ownership_change_for_a_home_that_is_not_theirs(client):
    _lot, _owner, ownership = _own()
    stranger = make_member(lots=[LotFactory()])
    client.force_login(stranger)
    # The prompt's "Yes" only ever opens the stranger's own home.
    response = _post_rename(client, "Mark Twain", different="deed")
    assert response.status_code == 302 and str(ownership.account_id) not in response["Location"]
    # A prefill naming someone else's account opens nothing on My home.
    from community.name_views import OWNERSHIP_PREFILL

    session = client.session
    session[OWNERSHIP_PREFILL] = {
        "account": ownership.account_id,
        "name": "Mark Twain",
        "ownership": ownership.pk,
        "panel": "deed",
    }
    session.save()
    page = client.get(reverse("my_lot")).content.decode()
    assert 'data-testid="ownership-change-prefilled"' not in page
    assert "Mark Twain" not in page


def test_a_mail_choice_stays_mail_while_a_new_owner_is_asked_again():
    """0.86.0 release review (B7): someone who chose mail as a household member
    keeps mail (notices and statements by mail) when they become an owner, and
    is still asked again; never moved from mail to email without choosing."""
    from core import my_items

    home = LotFactory()
    make_member(lots=[home])
    member = _contact("authorized", home)
    services.record_notice_choice(user=member, consent=False)
    person = _person(member)
    services.record_ownership(person=person, lot=LotFactory(), start_date=days_ago(1), actor=SYSTEM)
    profile = _profile(person)
    assert services.delivery_choice(profile) == "post" and profile.delivery_reset_at
    assert services.notice_choice_due(member) and services.delivery_reset_due(member)
    titles = [i.title for i in my_items.items_for(member)]
    assert "Choose how to get notices, statements and letters" in titles
    event = AuditEvent.objects.filter(action="profile.delivery_reset").latest("id")
    assert event.metadata == {"person_id": person.pk, "had": "post"}
    services.record_notice_choice(user=member, consent=False)
    profile = _profile(person)
    assert profile.delivery_reset_at is None and not services.notice_choice_due(member)


def test_the_owner_prompt_never_reveals_another_persons_name_but_the_board_flag_does(client):
    """0.86.0 release review (E3): a rename to a name someone else in the portal
    has, that shares a name with the co-owner (a married name), goes straight
    through for the owner (no prompt, so nothing reveals the other person);
    the board's card still flags it."""
    _lot, owner, ownership = _own()
    first = "Jane"
    PersonFactory(display_name=f"{first} Someone-Else")
    client.force_login(owner)
    response = _post_rename(client, f"{first} Someone-Else")
    page = response.content.decode() if response.status_code == 200 else ""
    assert "Are you trying to change ownership?" not in page
    [change] = _changes(ownership)
    assert change.name_looks_different is True
