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


def test_never_answered_notices_by_mail_statement_email_to_a_login_paper_without_one():
    lot = LotFactory()
    owner = make_member(lots=[lot])
    nologin = PersonFactory(display_name="Nia Nologin")
    services.record_ownership(person=nologin, lot=lot, start_date=days_ago(100), actor=SYSTEM)
    # The login: notices by mail (no consent), the statement by email (D42).
    assert services.notice_addresses(_person(owner).pk) == []
    assert owner.email in _emailed(lot) and _person(owner).pk not in _paper_people(lot)
    # No login: paper, whatever the choice.
    assert nologin.pk in _paper_people(lot)


def test_household_member_choice_covers_only_their_statement_email():
    lot = LotFactory()
    make_member(lots=[lot])
    member = _contact("authorized", lot)
    assert member.email in _emailed(lot)  # never answered: the email (D42)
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
