"""A home's account closes when its last owner leaves, whatever order and
dates the ownerships are recorded in (#458)."""

import datetime

import pytest

from audit.models import AuditEvent
from community.models import Account, AccountContact, Ownership, today
from community.services import (
    CommunityError,
    add_account_contact,
    end_account_contact,
    end_ownership,
    record_ownership,
    transfer_lot,
)
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core import policy
from core.scoping import system_access

pytestmark = pytest.mark.django_db


def ahead(days):
    return today() + datetime.timedelta(days=days)


class Home:
    def __init__(self):
        self.board = make_member(board=True)
        self.lot = LotFactory()
        self.first = self.own(PersonFactory(), days_ago(100))

    def own(self, person, start):
        return record_ownership(person=person, lot=self.lot, start_date=start, actor=self.board)

    def end(self, ownership, on):
        return end_ownership(ownership, end_date=on, actor=self.board)

    def sell(self, on, *buyers):
        return transfer_lot(
            self.lot,
            new_owners=list(buyers) or [PersonFactory()],
            transfer_date=on,
            actor=self.board,
        )

    def contact(self, start=None, user=None):
        user = user or make_member()
        row = add_account_contact(
            self.first.account,
            person=user.person,
            kind="authorized",
            start_date=start or days_ago(50),
            actor=self.board,
        )
        return user, row

    @property
    def account(self):
        return Account.objects.unscoped("test").get(pk=self.first.account_id)

    def sees(self, user, on=None):
        policy.invalidate_roles(user)
        return self.lot.pk in policy.roles_for(user, on).account_lot_ids


@pytest.fixture
def home():
    return Home()


def _row(contact):
    return AccountContact.objects.unscoped("test").get(pk=contact.pk)


def test_bringing_the_last_end_forward_closes_the_account_then(home):
    user, contact = home.contact()
    home.end(home.first, ahead(60))
    assert home.account.closed_on == ahead(60) and home.sees(user)
    home.end(home.first, today())
    assert home.account.closed_on == today()
    assert _row(contact).end_date == today() and not home.sees(user)


def test_a_sale_recorded_with_an_earlier_deed_date_gives_the_buyer_their_own_account(home):
    user, _contact = home.contact()
    home.end(home.first, today())
    buyer = home.sell(days_ago(10))[0]
    assert home.account.closed_on == days_ago(10)
    assert buyer.account_id != home.first.account_id
    assert buyer.account.opened_on == days_ago(10)
    assert not home.sees(user)


@pytest.mark.parametrize("later_first", [True, False])
def test_co_owners_leaving_on_different_days_close_it_on_the_last_one(home, later_first):
    other = home.own(PersonFactory(), days_ago(90))
    ends = [(home.first, ahead(40)), (other, ahead(5))]
    for ownership, on in ends if later_first else reversed(ends):
        home.end(ownership, on)
    assert home.account.closed_on == ahead(40)


def test_an_owner_added_before_a_planned_closing_keeps_the_account_open(home):
    user, contact = home.contact()
    home.end(home.first, ahead(30))
    assert _row(contact).end_date == ahead(30)
    stays = home.own(PersonFactory(), days_ago(1))
    assert stays.account_id == home.first.account_id
    assert home.account.closed_on is None and home.account.closed_recorded_at is None
    assert _row(contact).end_date is None and home.sees(user, ahead(31))


def test_a_leaving_owner_who_was_a_contact_does_not_come_back_with_it(home):
    leaver, contact = home.contact()
    deed = home.own(leaver.person, days_ago(20))
    home.end(home.first, ahead(30))
    home.end(deed, ahead(30))
    home.own(PersonFactory(), days_ago(1))
    assert home.account.closed_on is None
    assert _row(contact).end_date == ahead(30) and not home.sees(leaver, ahead(31))


def test_reopening_a_closed_account_does_not_give_old_contacts_access_again(home):
    user, contact = home.contact()
    home.end(home.first, days_ago(5))
    home.own(PersonFactory(), days_ago(8))
    assert home.account.closed_on is None
    assert _row(contact).end_date == days_ago(5) and not home.sees(user)


def test_an_owner_dated_before_a_recorded_sale_is_refused(home):
    home.sell(ahead(20))
    with pytest.raises(CommunityError, match="went to new owners on"):
        home.own(PersonFactory(), days_ago(1))
    assert home.account.closed_on == ahead(20)


def test_the_household_cannot_be_recorded_again_before_a_recorded_sale(home):
    home.sell(ahead(20))
    with pytest.raises(CommunityError, match="went to new owners on"):
        home.sell(days_ago(1), home.first.person, PersonFactory())
    assert home.account.closed_on == ahead(20)


def test_a_sale_dated_before_a_co_owner_began_is_refused_until_theirs_is_ended(home):
    late = home.own(PersonFactory(), days_ago(5))
    with pytest.raises(CommunityError, match="Use a later transfer date"):
        home.sell(days_ago(10))
    assert home.account.closed_on is None
    home.end(late, days_ago(5))
    buyer = home.sell(days_ago(10))[0]
    assert home.account.closed_on == days_ago(10)
    assert buyer.account_id != home.first.account_id


def test_re_recording_a_household_with_a_planned_closing_keeps_its_contacts(home):
    user, contact = home.contact()
    home.end(home.first, ahead(30))
    home.sell(today(), home.first.person, PersonFactory())
    assert home.account.closed_on is None
    assert _row(contact).end_date is None and home.sees(user)


def test_an_earlier_deed_date_joins_an_account_whose_closing_is_planned(home):
    home.end(home.first, ahead(30))
    early = home.own(PersonFactory(), days_ago(200))
    assert early.account_id == home.first.account_id
    assert home.account.opened_on == days_ago(200) and home.account.closed_on is None


def test_an_owner_dated_in_an_earlier_owners_time_is_refused_in_words(home):
    home.sell(days_ago(10))
    with pytest.raises(CommunityError, match="had other owners after that date"):
        home.own(PersonFactory(), days_ago(150))


def test_a_backdated_end_works_with_a_contact_added_after_it(home):
    user, contact = home.contact(start=days_ago(3))
    home.end(home.first, days_ago(10))
    assert home.account.closed_on == days_ago(10)
    assert _row(contact).end_date == days_ago(3) and not home.sees(user)


def test_a_contact_added_with_a_sale_planned_leaves_with_the_account(home):
    home.end(home.first, ahead(30))
    user, contact = home.contact()
    assert _row(contact).end_date == ahead(30)
    assert home.sees(user) and not home.sees(user, ahead(30))
    with pytest.raises(CommunityError, match="This account closes on"):
        home.contact(start=ahead(30))


def test_removing_a_contact_with_a_sale_planned_takes_effect_now(home):
    user, contact = home.contact()
    home.end(home.first, ahead(30))
    end_account_contact(_row(contact), actor=home.board)
    assert _row(contact).end_date == today() and not home.sees(user)
    ended = AuditEvent.objects.filter(action="account.contact_ended")
    assert ended.count() == 1
    end_account_contact(_row(contact), actor=home.board)  # already gone: nothing recorded
    assert ended.count() == 1


def test_an_owner_may_ask_to_remove_a_contact_with_a_sale_planned(home):
    from community.services import decide_account_change, request_account_change

    owner = make_member()
    home.own(owner.person, days_ago(90))
    _user, contact = home.contact()
    for ownership in Ownership.objects.unscoped("test").filter(lot=home.lot):
        home.end(ownership, ahead(30))
    change = request_account_change(
        home.account, action="remove", contact=_row(contact), actor=owner
    )
    decide_account_change(change, approve=True, actor=home.board)
    assert _row(contact).end_date == today()


def test_entries_follow_when_the_planned_closing_is_brought_forward(home):
    from ledger.models import LedgerEntry

    home.end(home.first, ahead(30))
    entry = LedgerEntry.objects.create(
        lot=home.lot,
        account=home.account,
        posted_on=days_ago(2),
        kind="assessment",
        amount_cents=5000,
        description="Dues",
    )
    buyer = home.sell(days_ago(10))[0]
    copy = LedgerEntry.objects.unscoped("test").get(moved_from=entry)
    assert copy.account_id == buyer.account_id


def test_undoing_a_merge_keeps_a_planned_sale(home):
    from community import merges

    keeper = PersonFactory()
    dup = home.first.person
    home.end(home.first, ahead(30))
    from community.models import MergeHow

    how = {"request": None, "how": MergeHow.SECOND, "actor": home.board}
    done = merges._do_merge(dup.pk, keeper.pk, **how)
    assert home.account.closed_on == ahead(30)
    merges._do_unmerge(done.pk, **how)
    held = Ownership.objects.unscoped("test").filter(person=dup, end_date__gt=today())
    assert [o.end_date for o in held] == [ahead(30)]
    assert home.account.closed_on == ahead(30)


def test_my_account_shows_the_sellers_account_until_the_sale():
    """#456: the page's header showed the buyer's account number."""
    from community.account_views import my_account_people

    home = Home()
    lot = LotFactory()
    seller = make_member(lots=[lot])
    with system_access("t"):
        before = Account.objects.get(lot=lot)
    transfer_lot(lot, new_owners=[PersonFactory()], transfer_date=ahead(20), actor=home.board)
    with system_access("t"):
        assert Account.objects.filter(lot=lot).count() == 2
    assert my_account_people(seller, lot.pk)["account"] == before


def test_a_planned_sale_that_falls_through_gives_the_sellers_their_account_back(home):
    """SIR-1001/SIR-1501: the buyers' account, never held, counted as sold to."""
    account = home.first.account_id
    (buyer,) = home.sell(ahead(20))
    home.end(buyer, ahead(20))  # called off: ended on its first day
    (again,) = home.sell(days_ago(0), home.first.person)
    assert again.account_id == account
    assert home.account.closed_on is None
    policy.invalidate_roles()


def test_undoing_a_merge_of_two_co_owners_keeps_the_planned_sale(home):
    """SIR-1502: the restored co-owner had no end date and stayed past the sale."""
    from community import merges
    from community.models import MergeHow

    dup, keeper = home.first.person, PersonFactory()
    home.own(keeper, days_ago(90))
    how = {"request": None, "how": MergeHow.SECOND, "actor": home.board}
    done = merges._do_merge(dup.pk, keeper.pk, **how)
    home.sell(ahead(30))
    merges._do_unmerge(done.pk, **how)
    rows = Ownership.objects.unscoped("test").filter(person=dup)
    assert not rows.filter(end_date__isnull=True).exists()
    assert rows.filter(end_date=ahead(30)).exists()


def test_a_contact_removed_during_a_transfer_stays_removed(home):
    """#461: the household's contacts are locked before they are kept, so a
    removal by someone else at that moment waits, then takes effect."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    home.contact()
    with CaptureQueriesContext(connection) as queries:
        home.sell(today(), home.first.person, PersonFactory())
    table = AccountContact._meta.db_table
    sql = [q["sql"] for q in queries if table in q["sql"]]
    locked = next(i for i, q in enumerate(sql) if q.startswith("SELECT") and "FOR UPDATE" in q)
    written = next(i for i, q in enumerate(sql) if q.startswith("UPDATE"))
    assert locked < written


def test_a_sale_before_one_already_recorded_is_refused(home):
    """0.161 review BUG-003: its buyers joined the later buyers' account."""
    later = home.sell(ahead(60))[0]
    with pytest.raises(CommunityError, match="is already recorded"):
        home.sell(ahead(30))
    assert home.account.closed_on == ahead(60)
    # Once those owners never held it, the missed sale can be recorded.
    home.end(later, ahead(60))
    missed = home.sell(ahead(30))[0]
    assert missed.account_id not in (home.first.account_id, later.account_id)
    assert home.account.closed_on == ahead(30)


def test_the_sellers_statement_names_their_own_account_until_the_sale(home):
    """0.161 review SEC-003: it printed the buyers' account number."""
    from ledger import letters

    home.sell(ahead(30))
    assert letters._recipients(home.lot)[3] == home.account.number


def test_a_changed_email_on_record_ends_the_codes_sent_to_the_old_one(home, monkeypatch):
    """0.161 review EXP-002."""
    from community import services
    from payments import services as payment_services

    ended = []
    monkeypatch.setattr(
        payment_services, "revoke_pay_codes", lambda pk, **kw: ended.append((pk, kw["reason"]))
    )
    person = home.first.person
    type(person).objects.unscoped("t").filter(pk=person.pk).update(email="")
    person.refresh_from_db()
    services.set_email_by_board(person, "morgan.first@example.com", actor=policy.SYSTEM)
    assert ended == []  # a first address: the mailed code still works (SIR-503)
    services.set_email_by_board(person, "morgan.new@example.com", actor=policy.SYSTEM)
    assert ended == [(home.first.account_id, "email_changed")]


def test_a_sale_while_nobody_owns_the_home_never_joins_a_later_sale(home):
    """0.161 review SIR-506: the buyers shared the later buyers' account."""
    home.sell(ahead(60))
    home.end(home.first, ahead(10))
    with pytest.raises(CommunityError, match="is already recorded"):
        home.sell(ahead(30))
