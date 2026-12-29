"""The security and payments review before owners get access (#650), and the opening
balances the first automatic payments wait for (#652). A fake stands in for
api.stripe.com: nothing here reaches the network."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import AccountContact, ContactKind
from community.tests.factories import make_member
from core.models import DelayedAction, DelayedActionEvent
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import opening_import
from ledger import services as ledger
from payments import autopay, opening_hold
from payments.tests.test_autopay import _account, _enrol, _intent_posts, _post_dues
from payments.tests.test_go_live_autopay import _first_charge

pytestmark = pytest.mark.django_db


def _other_payer(aw):
    user = make_member()
    with system_access("t"):
        AccountContact.objects.create(
            account=_account(aw["lot"]),
            person=user.person,
            kind=ContactKind.AUTHORIZED,
            start_date=timezone.localdate() - datetime.timedelta(days=30),
            recorded_by=aw["owner"],
        )
    return user


# --- Only the person whose card it is ---------------------------------------------------------


@pytest.mark.parametrize("owner_pays", [True, False])
def test_another_payer_never_changes_when_a_card_is_charged(client, aw, owner_pays):
    other = _other_payer(aw)
    payer, stranger = (aw["owner"], other) if owner_pays else (other, aw["owner"])
    _enrol(client, aw, "card", user=payer)
    with pytest.raises(autopay.AutopayError, match="Only the person whose card"):
        autopay.change_schedule(stranger, aw["lot"], schedule="annual", annual_month=1)
    assert autopay.state(_account(aw["lot"]).pk).schedule == autopay.MONTHLY
    autopay.change_schedule(payer, aw["lot"], schedule="annual", annual_month=1)
    # Nor the month of the year, nor back to monthly.
    for schedule, month in (("annual", 2), ("monthly", None)):
        with pytest.raises(autopay.AutopayError, match="Only the person whose card"):
            autopay.change_schedule(stranger, aw["lot"], schedule=schedule, annual_month=month)
    st = autopay.state(_account(aw["lot"]).pk)
    assert (st.schedule, st.annual_month) == (autopay.ANNUAL, 1)


def test_the_page_offers_the_switch_only_to_the_person_whose_card_it_is(client, aw):
    other = _other_payer(aw)
    _enrol(client, aw, "card")
    url = reverse("my_account") + f"?option=annual&home={aw['lot'].pk}"
    switch = reverse("autopay_schedule", args=[aw["lot"].pk]).encode()
    client.force_login(aw["owner"])
    assert switch in client.get(url).content
    client.force_login(other)
    page = client.get(url).content
    assert switch not in page and b"Only the person whose" in page


def test_the_payer_hears_when_someone_else_turns_it_off(
    client, aw, django_capture_on_commit_callbacks
):
    other = _other_payer(aw)
    _enrol(client, aw, "card")
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        autopay.cancel(other, aw["lot"])
    (note,) = [m for m in mail.outbox if "automatic payment was changed" in m.subject]
    assert note.to == [aw["owner"].email] and "turned your automatic payment off" in note.body


def test_nobody_is_told_of_their_own_change(client, aw, django_capture_on_commit_callbacks):
    _enrol(client, aw, "card")
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        autopay.cancel(aw["owner"], aw["lot"])
    assert not [m for m in mail.outbox if "automatic payment was changed" in m.subject]


def test_the_payer_hears_when_another_card_takes_over(
    client, aw, django_capture_on_commit_callbacks
):
    other = _other_payer(aw)
    _enrol(client, aw, "card")
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        _enrol(client, aw, "card", user=other)
    (note,) = [m for m in mail.outbox if "automatic payment was changed" in m.subject]
    assert note.to == [aw["owner"].email] and "in place of yours" in note.body


# --- The opening balances first (#652) ---------------------------------------------------------


def _credit(aw, cents):
    ledger.post_credit(
        lot=aw["lot"],
        amount_cents=cents,
        description=opening_import.WORDS,
        actor=SYSTEM,
        posted_on=aw["due"],
        reference=f"{opening_import.REF_PREFIX}1",
    )


@pytest.mark.parametrize("schedule", ["monthly", "annual"])
def test_nothing_is_charged_until_the_opening_balances_are_loaded(client, aw, schedule):
    _enrol(client, aw, "card")
    if schedule == "annual":
        autopay.change_schedule(
            aw["owner"], aw["lot"], schedule="annual", annual_month=aw["due"].month
        )
    _post_dues(aw)
    _first_charge(aw, aw["due"])
    noon = timezone.make_aware(datetime.datetime.combine(aw["due"], datetime.time(12)))
    autopay.run(noon)
    assert _intent_posts(aw["fake"]) == []
    # The owner had paid ahead: nothing to charge, once it is known.
    _credit(aw, 500_000)
    autopay.run(noon)
    assert _intent_posts(aw["fake"]) == []


@pytest.mark.parametrize("how", ["loaded", "none"])
def test_the_charge_goes_out_in_the_same_window_afterward(client, aw, how):
    _enrol(client, aw, "card")
    _post_dues(aw)
    _first_charge(aw, aw["due"])
    later = timezone.make_aware(datetime.datetime.combine(aw["due"], datetime.time(20)))
    autopay.run(later)
    assert _intent_posts(aw["fake"]) == []
    if how == "loaded":
        _credit(aw, 100)
    else:
        community.set_rule(
            key=opening_hold.NONE_RULE,
            value="true",
            citation="Board resolution (test)",
            actor=aw["board"],
        )
    autopay.run(later)
    assert len(_intent_posts(aw["fake"])) == 1


def test_without_a_first_charge_on_record_nothing_waits(client, aw):
    _enrol(client, aw, "card")
    _post_dues(aw)
    assert not opening_hold.held(aw["due"])
    autopay.run(timezone.make_aware(datetime.datetime.combine(aw["due"], datetime.time(12))))
    assert len(_intent_posts(aw["fake"])) == 1


def test_a_board_members_own_home_left_out_waits_for_its_balance(client, aw):
    _enrol(client, aw, "card")
    _post_dues(aw)
    _first_charge(aw, aw["due"])
    ledger.post_credit(
        lot=aw["other_lot"],
        amount_cents=100,
        description=opening_import.WORDS,
        actor=SYSTEM,
        posted_on=aw["due"],
        reference=f"{opening_import.REF_PREFIX}1",
    )
    action = DelayedAction.objects.create(
        kind=opening_import.KIND,
        delay_hours=0,
        payload={"lines": [], "own_left_out": [aw["lot"].pk]},
    )
    DelayedActionEvent.objects.create(action=action, kind="applied")
    now = timezone.make_aware(datetime.datetime.combine(aw["due"], datetime.time(12)))
    assert not opening_hold.held(aw["due"])
    autopay.run(now)
    assert _intent_posts(aw["fake"]) == []
    # The board is told until somebody loads it (stand-in SIR-4783).
    [item] = opening_hold.my_items(aw["board"])
    assert item.title == "Load the opening balance of 1 home more"
    assert "Automatic payments of 1 home wait" in opening_hold.board_words()
    _credit(aw, 100)
    assert opening_hold.my_items(aw["board"]) == [] and not opening_hold.board_words()
    autopay.run(now)
    assert len(_intent_posts(aw["fake"])) == 1


@pytest.mark.parametrize(
    ("days", "title"),
    [(15, ""), (14, "Load the opening balances by"), (0, "Load the opening balances now")],
)
def test_the_board_is_warned_two_weeks_ahead(aw, days, title):
    today = timezone.localdate()
    _first_charge(aw, today + datetime.timedelta(days=days))
    items = opening_hold.my_items(aw["board"])
    assert [i.title.startswith(title) for i in items] == ([True] if title else [])
    assert opening_hold.my_items(aw["owner"]) == []
    assert bool(opening_hold.board_words()) == (days == 0)


def test_nothing_is_sent_again_while_the_opening_balances_wait(client, aw, monkeypatch):
    """The board can record that there are none, and correct that while a charge that never
    reached Stripe is still unanswered."""
    _enrol(client, aw, "card")
    _post_dues(aw)
    aw["fake"].refuse_posts = 3  # the first try and its two resends
    autopay.run()
    with monkeypatch.context() as m:
        m.setattr(opening_hold, "holds", lambda lot_id: True)
        autopay.poll_attempts(timezone.now() + datetime.timedelta(minutes=11))
        assert not aw["fake"].intents
    autopay.poll_attempts(timezone.now() + datetime.timedelta(minutes=22))
    assert len(aw["fake"].intents) == 1
