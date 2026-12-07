"""D175 (owner 2026-12-07): "without an owner, no dues until owner assigned".
No monthly charge, special assessment installment or late fee for a home
with no current owner; charges begin with the first period starting on or
after the ownership's start; never back-charged; the board's note on the
home's page. Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from community import owned_homes
from community import services as community
from community.models import Person
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import services
from ledger import special_assessments as sa_service
from ledger.models import EntryKind, LedgerEntry

pytestmark = pytest.mark.django_db

D = datetime.date


def _rule(key, value):
    community.set_rule(key=key, value=value, citation="Declaration §7 (test)", actor=SYSTEM)


def _owner(lot, start):
    with system_access("t"):
        person = Person.objects.create(display_name=f"Owner of {lot.number}")
    community.record_ownership(person=person, lot=lot, start_date=start, actor=SYSTEM)
    return person


def _charges(lot, kind=EntryKind.ASSESSMENT):
    with system_access("t"):
        return list(LedgerEntry.objects.filter(lot=lot, kind=kind).order_by("posted_on"))


@pytest.fixture
def w():
    _rule("dues.monthly_cents", "7500")
    owned = LotFactory()
    _owner(owned, D(2024, 1, 1))
    empty = LotFactory()
    return {"owned": owned, "empty": empty, "board": make_member(board=True)}


def test_the_helper_counts_homes_with_an_owner_on_a_date(w):
    assert owned_homes.owned_lot_ids(D(2026, 10, 1)) == {w["owned"].pk}
    assert owned_homes.counted_homes(D(2026, 10, 1)) == 1
    assert owned_homes.uncounted_homes(D(2026, 10, 1)) == 1 + 0  # the empty home
    later = _owner(w["empty"], D(2026, 10, 15))
    assert later
    assert w["empty"].pk not in owned_homes.owned_lot_ids(D(2026, 10, 1))
    assert w["empty"].pk in owned_homes.owned_lot_ids(D(2026, 11, 1))
    assert owned_homes.no_charge_words(2) == "2 homes without owners: no charge"
    assert owned_homes.not_counted_words(1) == "1 home without owners is not counted"


def test_no_monthly_charge_for_a_home_without_an_owner(w):
    created = services.post_monthly_assessments(year=2026, month=10, actor=SYSTEM)
    assert created == 1
    assert len(_charges(w["owned"])) == 1 and _charges(w["empty"]) == []
    with system_access("t"):
        event = AuditEvent.objects.filter(action="ledger.assessments_posted").latest("id")
    assert event.metadata["without_owner"] == 1 and event.metadata["lots"] == 1


def test_charges_begin_with_the_first_period_on_or_after_the_start(w):
    _owner(w["empty"], D(2026, 10, 15))  # mid-October deed
    for month in (10, 11, 12):
        services.post_monthly_assessments(year=2026, month=month, actor=SYSTEM)
    periods = [e.period for e in _charges(w["empty"])]
    assert periods == ["2026-11", "2026-12"]  # October is not charged


def test_an_owner_from_the_first_of_the_month_is_charged_that_month(w):
    _owner(w["empty"], D(2026, 10, 1))
    services.post_monthly_assessments(year=2026, month=10, actor=SYSTEM)
    assert [e.period for e in _charges(w["empty"])] == ["2026-10"]


def test_no_back_charge_when_an_owner_with_an_old_deed_date_arrives(w):
    for month in (8, 9, 10):
        services.post_monthly_assessments(year=2026, month=month, actor=SYSTEM)
    assert _charges(w["empty"]) == []
    _owner(w["empty"], D(2026, 7, 1))  # recorded now, deed date in the past
    services.post_monthly_assessments(year=2026, month=11, actor=SYSTEM)
    assert [e.period for e in _charges(w["empty"])] == ["2026-11"]  # nothing earlier


def test_the_home_page_tells_the_board_about_earlier_months(client, w):
    for month in (8, 9, 10):
        services.post_monthly_assessments(year=2026, month=month, actor=SYSTEM)
    _owner(w["empty"], D(2026, 8, 1))
    note = services.uncharged_since_owner(w["empty"], today=D(2026, 11, 2))
    assert note == {"since": D(2026, 8, 1), "months": 3, "prorated_cents": None}
    assert services.uncharged_since_owner(w["owned"], today=D(2026, 11, 2)) is None
    client.force_login(w["board"])
    page = client.get(reverse("lot_detail", args=[w["empty"].pk]))
    assert b'data-testid="uncharged-note"' in page.content
    assert b"charges for earlier months were not posted. Add any that are owed by hand." in (
        page.content
    )
    assert reverse("lot_chargeback", args=[w["empty"].pk]).encode() in page.content
    other = client.get(reverse("lot_detail", args=[w["owned"].pk]))
    assert b'data-testid="uncharged-note"' not in other.content


def test_an_owner_never_sees_the_note(client, w):
    for month in (8, 9):
        services.post_monthly_assessments(year=2026, month=month, actor=SYSTEM)
    owner = make_member(lots=[])
    with system_access("t"):
        person = Person.objects.get(user=owner)
    community.record_ownership(
        person=person, lot=w["empty"], start_date=D(2026, 7, 1), actor=SYSTEM
    )
    client.force_login(owner)
    page = client.get(reverse("lot_detail", args=[w["empty"].pk]))
    assert b'data-testid="uncharged-note"' not in page.content


def test_the_board_message_counts_homes_without_owners(client, w):
    client.force_login(w["board"])
    response = client.post(reverse("ledger_home"), {"period": "2026-10"}, follow=True)
    assert b"1 home without owners: no charge" in response.content


def test_posted_and_missed_checks_count_only_homes_with_an_owner(w):
    import time_machine

    with time_machine.travel(datetime.datetime(2026, 10, 2, 12, tzinfo=datetime.UTC)):
        services.post_monthly_assessments(year=2026, month=10, actor=SYSTEM)
        status = services.auto_post_status()
        months = {
            m["value"]: m
            for m in services.assessment_months(datetime.date(2026, 10, 2), back=0, ahead=0)
        }
    assert status["complete"] and not status["missed"]
    assert months["2026-10"]["posted"] and not months["2026-10"]["partly"]


def test_no_special_assessment_installment_for_a_home_without_an_owner(w):
    today = D(2026, 10, 5)
    import time_machine

    with time_machine.travel(datetime.datetime(2026, 10, 5, 12, tzinfo=datetime.UTC)):
        sa = sa_service.levy(
            title="Pond dredging",
            purpose="Dredge the pond",
            total_cents=20000,
            due_dates=[today + datetime.timedelta(days=10), today + datetime.timedelta(days=40)],
            resolution_ref="Resolution 2026-20",
            actor=w["board"],
        )
    # Shares as levied: both homes have one (the split is unchanged).
    with system_access("t"):
        assert sa.shares.count() == 2
    sa_service.post_due(today=today + datetime.timedelta(days=11), assessment=sa)
    assert len(_charges(w["owned"], EntryKind.SPECIAL_ASSESSMENT)) == 1
    assert _charges(w["empty"], EntryKind.SPECIAL_ASSESSMENT) == []
    # An owner arrives after the first installment: only the second is charged.
    _owner(w["empty"], today + datetime.timedelta(days=20))
    sa_service.post_due(today=today + datetime.timedelta(days=41), assessment=sa)
    assert len(_charges(w["empty"], EntryKind.SPECIAL_ASSESSMENT)) == 1
    assert len(_charges(w["owned"], EntryKind.SPECIAL_ASSESSMENT)) == 2


def test_no_late_fee_for_a_home_without_an_owner(w):
    _rule("late_fee.cents", "2500")
    _rule("late_fee.grace_days", "15")
    services.post_monthly_assessments(year=2026, month=10, actor=SYSTEM)
    with system_access("t"):
        # A charge already on the empty home (posted before this rule), unpaid.
        LedgerEntry.objects.create(
            lot=w["empty"],
            posted_on=D(2026, 10, 1),
            kind=EntryKind.ASSESSMENT,
            amount_cents=7500,
            period="2026-10",
            description="Assessment - October 2026",
        )
    rows = services.late_fee_candidates(year=2026, month=10, on=D(2026, 10, 20))
    assert [r["lot"].pk for r in rows] == [w["owned"].pk]


def test_no_special_assessment_late_fee_for_a_home_without_an_owner(w):
    _rule("late_fee.cents", "2500")
    _rule("late_fee.grace_days", "15")
    lot_ids = {r["lot"].pk for r in sa_service.late_fee_candidates(D(2027, 1, 1))}
    assert w["empty"].pk not in lot_ids


def test_every_charge_generator_follows_the_rule():
    """The generators that post per home on their own: each one reads the
    owned homes (a source check, so a new generator is noticed)."""
    import inspect

    from ledger import interest

    for fn in (
        services.post_monthly_assessments,
        services.late_fee_candidates,
        sa_service.post_due,
        sa_service.late_fee_candidates,
    ):
        assert "owned_homes" in inspect.getsource(fn), fn.__name__
    # Interest needs an open account on its date (no owner, no open account).
    assert "open_accounts" in inspect.getsource(interest.candidates)


# --- D175 addendum: prorate the first owner, whole months on sales -------------------------


@pytest.mark.parametrize(
    ("start", "expected"),
    [
        (D(2026, 9, 20), (2750, 11, 30)),  # 11 of 30 days of 7500
        (D(2026, 10, 21), (2661, 11, 31)),  # 7500 * 11 / 31 = 2661.29
        (D(2026, 2, 15), (3750, 14, 28)),  # February
        (D(2028, 2, 15), (3879, 15, 29)),  # leap year: 7500 * 15 / 29 = 3879.31
        (D(2026, 10, 1), (7500, 31, 31)),  # the 1st: the whole month
        (D(2026, 10, 31), (242, 1, 31)),  # the last day: one day (241.94 -> 242)
        (D(2026, 4, 30), (250, 1, 30)),
    ],
)
def test_prorated_cents(start, expected):
    assert services.prorated_cents(7500, start) == expected


def test_half_cents_round_up():
    # 100 * 1 / 8 is not possible (no 8-day month); 50 * 15 / 30 = 25 exactly,
    # 1 * 15 / 30 = 0.5 rounds up to 1.
    assert services.prorated_cents(1, D(2026, 9, 16))[0] == 1
    assert services.prorated_cents(3, D(2026, 9, 16))[0] == 2  # 1.5 -> 2


def test_a_first_owner_is_charged_by_day_for_the_first_month(w):
    services.post_monthly_assessments(year=2026, month=8, actor=SYSTEM)  # charges began
    _owner(w["empty"], D(2026, 9, 20))
    for month in (9, 10):
        services.post_monthly_assessments(year=2026, month=month, actor=SYSTEM)
    first, second = _charges(w["empty"])
    assert (first.period, first.amount_cents) == ("2026-09", 2750)
    assert first.description.endswith("(Prorated: 11 of 30 days)")
    assert first.posted_on == D(2026, 9, 20)
    assert (second.period, second.amount_cents) == ("2026-10", 7500)
    assert "Prorated" not in second.description


def test_a_first_owner_after_the_month_was_posted_is_charged_at_once(w):
    import time_machine

    with time_machine.travel(datetime.datetime(2026, 10, 1, 9, tzinfo=datetime.UTC)):
        services.post_monthly_assessments(year=2026, month=10, actor=SYSTEM)
    with time_machine.travel(datetime.datetime(2026, 10, 21, 15, tzinfo=datetime.UTC)):
        _owner(w["empty"], D(2026, 10, 21))
    (charge,) = _charges(w["empty"])
    assert (charge.period, charge.amount_cents) == ("2026-10", 2661)
    assert charge.description.endswith("(Prorated: 11 of 31 days)")


def test_a_sale_is_never_prorated(w):
    with system_access("t"):
        buyer = Person.objects.create(display_name="Buyer")
    community.transfer_lot(
        w["owned"], new_owners=[buyer], transfer_date=D(2026, 10, 20), actor=SYSTEM
    )
    for month in (10, 11):
        services.post_monthly_assessments(year=2026, month=month, actor=SYSTEM)
    charges = _charges(w["owned"])
    assert [c.amount_cents for c in charges] == [7500, 7500]
    assert all("Prorated" not in c.description for c in charges)
    assert services.first_owner_start(w["owned"].pk, 2026, 10) is None


def test_a_co_owner_added_is_never_prorated(w):
    _owner(w["owned"], D(2026, 10, 20))  # joins an owned home
    assert services.first_owner_start(w["owned"].pk, 2026, 10) is None


def test_the_setting_switches_proration_off(w):
    services.post_monthly_assessments(year=2026, month=8, actor=SYSTEM)
    _rule("dues.prorate_first_month", "false")
    _owner(w["empty"], D(2026, 9, 20))
    services.post_monthly_assessments(year=2026, month=9, actor=SYSTEM)
    assert _charges(w["empty"]) == []


def test_only_the_monthly_charge_is_prorated(w):
    """Special assessment installments are whole or nothing (D175)."""
    import inspect

    assert "prorated" not in inspect.getsource(sa_service.post_due)


def test_a_past_first_month_is_not_back_charged_but_the_note_says_what_it_was(w):
    for month in (8, 9, 10):
        services.post_monthly_assessments(year=2026, month=month, actor=SYSTEM)
    _owner(w["empty"], D(2026, 8, 20))  # recorded in November, deed in August
    assert _charges(w["empty"]) == []
    note = services.uncharged_since_owner(w["empty"], today=D(2026, 11, 2))
    assert note["prorated_cents"] == services.prorated_cents(7500, D(2026, 8, 20))[0]
    assert (note["prorated_days"], note["prorated_of"]) == (12, 31)


def test_the_setting_is_on_the_charge_step_and_the_board_is_told(
    w, django_capture_on_commit_callbacks
):
    from unittest import mock

    from community.setup import rules_for

    assert "dues.prorate_first_month" in {spec.key for spec in rules_for("charge")}
    with (
        mock.patch("community.tasks.notify_board.defer") as told,
        django_capture_on_commit_callbacks(execute=True),
    ):
        community.set_rule(
            key="dues.prorate_first_month",
            value="false",
            citation="Board resolution 2026-30 (test)",
            actor=w["board"],
        )
    told.assert_called_once_with(kind="prorate_changed")
    with system_access("t"):
        event = AuditEvent.objects.filter(action="community.rule_changed").latest("id")
    assert event.metadata["key"] == "dues.prorate_first_month"


def test_nothing_is_prorated_before_the_portals_charges_began(w):
    """Setup: no monthly charge posted yet, so no first owner and no note."""
    _owner(w["empty"], D(2026, 9, 20))
    assert services.charges_began() is None
    assert services.first_owner_start(w["empty"].pk, 2026, 9) is None
    assert services.uncharged_since_owner(w["empty"], today=D(2026, 11, 2)) is None
    services.post_monthly_assessments(year=2026, month=9, actor=SYSTEM)
    assert _charges(w["empty"]) == []  # no owner on September 1st: whole months from October
    services.post_monthly_assessments(year=2026, month=10, actor=SYSTEM)
    assert [(c.period, c.amount_cents) for c in _charges(w["empty"])] == [("2026-10", 7500)]


@pytest.mark.parametrize("charges_first", [False, True])
def test_go_live_address_only_then_owners_with_old_deeds_are_ordinary_owners(charges_first):
    """Coordinator 2026-12-07: the board loads the homes address-only, then
    the owners with deed dates years back (the previous manager billed them):
    no note, no proration, a normal whole first charge."""
    from community import register_import as ri

    _rule("dues.monthly_cents", "7500")
    header = "lot,street_address,owner_name,owner_email,owner_since,ownership_type"
    homes = f"{header}\n1,100 Fictional Lane,,,,\n2,102 Fictional Lane,,,,\n"
    ri.write(ri.check(ri.read_csv(homes.encode())), actor=SYSTEM)
    if charges_first:
        # The portal's charges began before the owners were loaded (homes
        # without owners are not charged, so a home with an owner is needed).
        LotFactory(number=9)
        _owner(LotFactory(number=10), D(2020, 1, 1))
        services.post_monthly_assessments(year=2026, month=10, actor=SYSTEM)
    owners = (
        f"{header}\n1,100 Fictional Lane,Pat Example,,2015-06-14,\n"
        "2,102 Fictional Lane,Sam Example,,2019-03-02,\n"
    )
    ri.write(ri.check(ri.read_csv(owners.encode())), actor=SYSTEM)
    services.post_monthly_assessments(year=2026, month=11, actor=SYSTEM)
    with system_access("t"):
        from community.models import Lot

        for number in (1, 2):
            lot = Lot.objects.get(number=number)
            assert [(c.period, c.amount_cents) for c in _charges(lot)] == [("2026-11", 7500)]
            assert all("Prorated" not in c.description for c in _charges(lot))
            assert services.uncharged_since_owner(lot, today=D(2026, 11, 2)) is None
