"""Site use: who finishes the owner setup steps and who leaves (D-SETUP-FUNNEL,
owner 2026-12-22)."""

from __future__ import annotations

import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from accounts.models import Invitation, InvitationChannel
from analytics import services, setup_funnel
from analytics.models import DailyCount
from audit.services import record_event
from community.models import ContactProfile, OwnerSetupProgress, Person, Role
from community.tests.factories import LotFactory, PersonFactory, make_member
from core.scoping import system_access
from payments.models import AutopaySetup, SetupState

pytestmark = pytest.mark.django_db

NOW = timezone.now
LONG = datetime.timedelta(days=3)


@pytest.fixture(autouse=True)
def recording(settings):
    settings.SITE_USE_RECORDING = True


@pytest.fixture
def board():
    return make_member(board=True, lots=[LotFactory()])


def _report(board, **params):
    return setup_funnel.report(actor=board, filters=services.parse_filters(params))


def _at(*passed, active=False, finished=False, reminded=None, user=None, lot=None):
    """An owner who passed these steps, then stopped three days ago."""
    lot = lot or LotFactory()
    user = user or make_member(lots=[lot], mfa=False)
    when = NOW() if active else NOW() - LONG
    with system_access("t"):
        person = Person.objects.get(user=user)
        OwnerSetupProgress.objects.create(
            person=person,
            started_at=when,
            last_step_at=when,
            finished_at=when if finished else None,
            reminded_at=reminded,
            **{f"{s}_at": when for s in passed},
        )
    person.test_lot = lot
    return person


def _chose(person):
    with system_access("t"):
        ContactProfile.objects.update_or_create(
            person=person, defaults={"consent_changed_at": NOW()}
        )


def _setup(person, state, n=0):
    from payments import autopay

    with system_access("t"):
        AutopaySetup.objects.create(
            nonce=f"n{person.pk}-{n}",
            lot=person.test_lot,
            account=autopay._current_account(person.test_lot.pk),
            person=person,
            user=person.user,
            method_type="card",
            customer_id="cus_test",
            state=state,
            expires_at=NOW(),
        )


def _outcomes(card):
    return {o["label"]: o["n"] for o in card["outcomes"]}


# --- Setup, step by step ---------------------------------------------------------------------


def test_finished_left_and_partway_now_are_told_apart(board):
    for _ in range(4):
        _at("home", "reach", "pay", finished=True)
    for _ in range(3):
        _at("home")
    for _ in range(3):
        _at("home", "reach", active=True)
    data = _report(board)
    assert data["setup"] == {
        "started": "10",
        "finished": "4",
        "left": "3",
        "left_share": "30%",
        "now": "3",
    }
    rows = {r["key"]: (r["opened"], r["on"], r["left"]) for r in data["steps"]}
    assert rows == {"home": ("10", "10", "0"), "reach": ("10", "7", "3"), "pay": ("7", "4", "0")}


def test_the_delivery_step_tells_chose_from_went_on_without_and_left(board):
    for _ in range(4):
        _chose(_at("home", "reach"))
    for _ in range(3):
        _at("home", "reach")
    for _ in range(5):
        _at("home")
    reach = _report(board)["reach"]
    assert reach["opened"] == "12"
    assert _outcomes(reach) == {"Chose email or mail": "4"}
    assert (reach["skipped"], reach["left"], reach["now"]) == ("3", "5", "0")


def test_the_paying_step_tells_every_outcome_apart(board):
    want = {
        SetupState.DONE: 3,
        SetupState.WAITING: 4,
        SetupState.FAILED: 5,
        SetupState.OPEN: 3,
        SetupState.EXPIRED: 3,
    }
    for state, n in want.items():
        for _ in range(n):
            _setup(_at("home", "reach"), state)
    for _ in range(3):
        _at("home", "reach", "pay", finished=True)
    for _ in range(4):
        _at("home", "reach")
    pay = _report(board)["pay"]
    assert _outcomes(pay) == {
        "Set up automatic payments": "3",
        "Already covered by someone in the home": "0",
        "Waiting for their bank to confirm": "4",
        "Card or bank set-up failed": "5",
        "Opened the payment page, didn't finish": "6",
    }
    assert (pay["opened"], pay["skipped"], pay["left"]) == ("25", "3", "4")


def test_a_set_up_that_worked_counts_once_whatever_came_before_or_after(board):
    for _ in range(3):
        person = _at("home", "reach", "pay")
        _setup(person, SetupState.FAILED, 1)
        _setup(person, SetupState.DONE, 2)
        _setup(person, SetupState.EXPIRED, 3)
    assert _outcomes(_report(board)["pay"])["Set up automatic payments"] == "3"


def test_a_co_owner_of_a_home_that_pays_automatically_is_covered(board, monkeypatch):
    from types import SimpleNamespace

    from payments import autopay

    for _ in range(3):
        lot = LotFactory()
        payer = _at("home", "reach", "pay", lot=lot)
        _setup(payer, SetupState.DONE)
        _at("home", "reach", "pay", lot=lot)
    monkeypatch.setattr(autopay, "state", lambda _id: SimpleNamespace(status=autopay.ON))
    out = _outcomes(_report(board)["pay"])
    assert out["Set up automatic payments"] == "3"
    assert out["Already covered by someone in the home"] == "3"
    # Canceled since: the co-owner is no longer covered.
    monkeypatch.setattr(autopay, "state", lambda _id: SimpleNamespace(status=autopay.OFF))
    pay = _report(board)["pay"]
    assert _outcomes(pay)["Already covered by someone in the home"] == "0"
    assert pay["skipped"] == "3"


def test_a_bank_still_confirming_outlasts_a_later_try(board):
    for _ in range(3):
        person = _at("home", "reach", "pay")
        _setup(person, SetupState.WAITING, 1)
        _setup(person, SetupState.EXPIRED, 2)
    assert _outcomes(_report(board)["pay"])["Waiting for their bank to confirm"] == "3"


def test_an_owner_on_the_payment_page_now_has_not_left(board):
    for _ in range(3):
        _setup(_at("home", "reach", active=True), SetupState.OPEN)
    pay = _report(board)["pay"]
    assert (pay["now"], pay["left"]) == ("3", "0")
    assert _outcomes(pay)["Opened the payment page, didn't finish"] == "0"


def test_a_choice_made_before_becoming_an_owner_is_asked_again(board):
    for _ in range(3):
        person = _at("home", "reach")
        _chose(person)
        with system_access("t"):
            ContactProfile.objects.filter(person=person).update(delivery_reset_at=NOW())
    reach = _report(board)["reach"]
    assert (_outcomes(reach)["Chose email or mail"], reach["skipped"]) == ("0", "3")


def test_a_step_added_later_is_not_counted_for_those_who_finished(board, monkeypatch):
    from community import owner_setup

    for _ in range(3):
        _at("home", "reach", "pay", finished=True)
    monkeypatch.setattr(owner_setup, "steps", lambda _r=None: ["home", "reach", "pay", "helper"])
    data = _report(board)
    assert data["setup"]["finished"] == "3"
    assert data["steps"][-1]["opened"] == "0"


# --- Reminder, problems, never started, signing up -------------------------------------------


def test_the_reminder_counts_only_those_who_finished_after_it(board):
    before, after = NOW() - datetime.timedelta(days=9), NOW()
    for _ in range(3):
        _at("home", finished=True, reminded=before)
    for _ in range(4):
        _at("home", reminded=before)
    for _ in range(3):
        _at("home", finished=True, reminded=after)  # finished before it went out
    assert _report(board)["reminder"] == {"sent": "10", "back": "3", "share": "30%"}


def test_problems_count_refused_codes_and_dead_links(board, client):
    for _ in range(3):
        record_event("invite.code_refused", metadata={"reason": "letter_code"})
    record_event("invite.code_refused", metadata={"reason": "email_code"})
    for _ in range(4):
        assert client.get(reverse("invite_landing", args=["not-a-real-token"])).status_code == 404
    got = [p["n"] for p in _report(board)["problems"]]
    assert got == ["3", "fewer than 3", "4"]


def _invited(*, lot=None, channel=InvitationChannel.EMAIL, login=False, **kw):
    from community import services as community
    from core.policy import SYSTEM

    lot = lot or LotFactory()
    if login:
        user = make_member(lots=[lot], mfa=kw.pop("mfa", False))
        with system_access("t"):
            person = Person.objects.get(user=user)
    else:
        person = PersonFactory()
        community.record_ownership(
            person=person, lot=lot, start_date=datetime.date(2020, 1, 1), actor=SYSTEM
        )
    with system_access("t"):
        Invitation.objects.create(
            person=person,
            email="x@example.com",
            channel=channel,
            expires_at=NOW() + LONG,
            **{"sent_at": NOW(), **kw},
        )
    return lot


def test_homes_that_never_started_are_split_by_letter_and_email(board):
    for _ in range(3):
        _invited(channel=InvitationChannel.PAPER, mailed_at=NOW())
    for _ in range(4):
        _invited()
    _invited(channel=InvitationChannel.PAPER)  # printed, still on the desk
    # Emailed, then replaced by a letter still on the desk: still invited by email.
    _invited(revoked_at=NOW())
    with system_access("t"):
        old = Invitation.objects.latest("pk")
        Invitation.objects.create(
            person_id=old.person_id,
            email="x@example.com",
            channel=InvitationChannel.PAPER,
            expires_at=NOW() + LONG,
            sent_at=NOW(),
        )
    # None of these is a home that never started.
    _invited(opened_at=NOW())
    _invited(login=True)
    _invited(revoked_at=NOW())
    _invited(sent_at=None)
    # Two owners of one home are one home; one of them opening it is a start.
    lot = _invited()
    _invited(lot=lot)
    lot = _invited()
    _invited(lot=lot, opened_at=NOW())
    # Opened, then replaced by a new invitation: still opened.
    _invited(opened_at=NOW())
    with system_access("t"):
        old = Invitation.objects.latest("pk")
        Invitation.objects.filter(pk=old.pk).update(revoked_at=NOW())
        Invitation.objects.create(
            person_id=old.person_id,
            email="x@example.com",
            channel=InvitationChannel.PAPER,
            expires_at=NOW() + LONG,
            sent_at=NOW(),
        )
    assert _report(board)["never"] == {"letter": "3", "email": "6"}


def test_signing_up_shows_how_far_invited_owners_got(board):
    for _ in range(4):
        _invited()
    for _ in range(3):
        _invited(opened_at=NOW())
    for _ in range(3):
        _invited(login=True, accepted_at=NOW())
    for _ in range(5):
        _invited(login=True, accepted_at=NOW(), mfa=True)
    _invited(revoked_at=NOW())
    rows = _report(board)["signups"]
    assert [r["n"] for r in rows] == ["15", "11", "8", "5"]
    assert [r["lost"] for r in rows] == ["", "4", "3", "3"]


# --- Small numbers, and who may read it ------------------------------------------------------


def test_small_outcomes_cannot_be_worked_out_from_the_rest():
    few, dash = services.FEWER, services.HIDDEN
    assert setup_funnel._outcomes([20, 1, 0]) == [dash, few, "0"]
    assert setup_funnel._outcomes([20, 5]) == ["20", "5"]
    # Fewer than three in all: not even which outcome it was.
    assert setup_funnel._outcomes([2, 0]) == [dash, dash]
    assert setup_funnel._outcomes([0, 0]) == ["0", "0"]


def test_the_step_table_never_gives_away_a_hidden_outcome(board):
    """The table counts who stopped on the step; the card, those of them with no
    outcome: a difference of one would be that one owner's failed set-up."""
    for _ in range(3):
        _at("home", "reach")
    _setup(_at("home", "reach"), SetupState.FAILED)
    data = _report(board)
    assert {r["key"]: r["left"] for r in data["steps"]}["pay"] == "4"
    assert data["pay"]["left"] == services.HIDDEN
    assert set(_outcomes(data["pay"]).values()) == {services.HIDDEN}


def _numbers(card):
    return {**_outcomes(card), "skipped": card["skipped"], "left": card["left"], "now": card["now"]}


def test_a_step_passed_by_one_owner_tells_nothing_of_their_choice(board):
    """The step table says one owner went past the delivery step: who, Roll-out
    names. What they chose there is in none of the card's numbers."""
    _chose(_at("home", "reach"))
    for _ in range(3):
        _chose(_at("home"))
    data = _report(board)
    assert {r["key"]: r["on"] for r in data["steps"]}["reach"] == services.FEWER
    assert set(_numbers(data["reach"]).values()) == {services.HIDDEN}


@pytest.mark.parametrize("active", [False, True])
def test_one_who_stopped_with_an_outcome_is_not_the_gap_between_two_totals(board, active):
    """Four set up and one of them stopped on the step: opened, passed and the
    outcomes all shown would leave exactly that one."""
    from community.owner_setup import FIELDS

    assert set(FIELDS) >= {"home", "reach"}
    for _ in range(4):
        _chose(_at("home", "reach"))
    for _ in range(3):
        _at("home", "reach")
    _chose(_at("home", active=active))
    for _ in range(4):
        _at("home")
    card = _report(board)["reach"]
    numbers = _numbers(card)
    assert numbers["left"] == numbers["now"] == services.HIDDEN
    outcomes = (numbers["Chose email or mail"], numbers["skipped"])
    if active:  # alone at the step: left out of every number, and the card says so
        assert card["apart"] and outcomes == ("4", "3")
    else:  # one of five: an outcome is hidden, so the shown ones never add up to it
        assert not card["apart"] and services.HIDDEN in outcomes


@pytest.mark.parametrize("stopped", [1, 2])
def test_a_card_reads_the_same_whatever_the_few_who_stopped_chose(stopped):
    """Roll-out names them: every number of the card, the hidden ones too, and the
    step table must not depend on whether they chose."""

    def page(chose, went_on, with_choice, active):
        def one(n, at):
            opened = frozenset({"home", "reach"})
            return setup_funnel._Owner(n, n, opened, opened - {at}, at, not at, bool(at) and active)

        passed = [one(n, "") for n in range(chose + went_on)]
        few = [one(100 + n, "reach") for n in range(stopped)]
        who = set(range(chose)) | {100 + n for n in range(with_choice)}
        owners = passed + few
        card = setup_funnel._card(owners, "reach", [("Chose", who)])
        return card, setup_funnel._step_row(owners, "reach")

    for chose in range(6):
        for went_on in range(6):
            for active in (False, True):
                pages = [page(chose, went_on, n, active) for n in range(stopped + 1)]
                assert all(p == pages[0] for p in pages), (chose, went_on)
                assert "0" not in _numbers(pages[0][0]).values()


def test_the_dates_and_role_never_narrow_what_owners_chose(board):
    """Roll-out names who started when: a day's total would tell what they chose."""
    for _ in range(3):
        _chose(_at("home", "reach"))
    old = (timezone.localdate() - datetime.timedelta(days=90)).isoformat()
    every, narrow = _report(board), _report(board, **{"from": old, "to": old, "role": "tenant"})
    for key in ("setup", "steps", "reach", "pay", "reminder", "never", "signups"):
        assert every[key] == narrow[key]


@pytest.mark.parametrize("roles", [[], [Role.MANAGER], [Role.SYSADMIN], [Role.AUDITOR]])
def test_only_the_board_reads_the_totals(roles):
    with pytest.raises(PermissionDenied):
        _report(make_member(lots=[LotFactory()], roles=roles))


def test_the_page_shows_the_totals_and_never_a_name(client, board):
    people = [_at("home") for _ in range(3)] + [_at("home", "reach", "pay", finished=True)]
    client.force_login(board)
    page = client.get(reverse("site_use")).content.decode()
    section = page.split('data-testid="setup-funnel"', 1)[1].split(
        'data-testid="site-use-filters"', 1
    )[0]
    assert "Left partway" in section and "fewer than 3" in section
    for box in ("setup-reach", "setup-reminder", "setup-pay", "setup-never", "setup-problems"):
        assert f'data-testid="{box}"' in section
    for person in people:
        assert person.display_name not in section
        assert person.test_lot.label not in section


def test_the_page_says_so_before_anyone_starts(client, board):
    client.force_login(board)
    page = client.get(reverse("site_use")).content.decode()
    assert "No owner has started the setup steps yet." in page
    assert 'data-testid="setup-pay"' not in page


# --- Visits by phone or computer -------------------------------------------------------------


def _counts():
    return {
        (c.kind, c.name): c.count
        for c in DailyCount.objects.filter(kind__in=["setup_opened", "setup_passed"])
    }


def test_a_visit_counts_each_step_once_opened_and_passed(client):
    client.force_login(make_member(lots=[LotFactory()]))
    home = reverse("owner_setup_step", args=["home"])
    client.get(home)
    client.get(home)
    assert _counts() == {("setup_opened", "home"): 1}
    client.post(home, {"action": "skip"})
    client.post(home, {"action": "next"})
    client.get(reverse("owner_setup_step", args=["reach"]))
    assert _counts() == {
        ("setup_opened", "home"): 1,
        ("setup_passed", "home"): 1,
        ("setup_opened", "reach"): 1,
    }


def test_a_practice_run_is_never_counted(client):
    client.force_login(make_member(board=True, lots=[LotFactory()]))
    client.post(reverse("owner_setup_try"), {"scenario": "email"})
    home = reverse("owner_setup_step", args=["home"])
    assert client.get(home).status_code == 200
    client.post(home, {"action": "next"})
    assert _counts() == {}
    with system_access("t"):
        assert not OwnerSetupProgress.objects.exists()


def test_visits_are_split_by_device_and_follow_the_dates(board):
    today = timezone.localdate()

    def seed(kind, device, count, day=today):
        DailyCount.objects.create(
            day=day, kind=kind, name="reach", role="owner", device=device, count=count
        )

    seed("setup_opened", "phone", 10)
    seed("setup_passed", "phone", 6)
    seed("setup_opened", "desktop", 5)
    seed("setup_passed", "desktop", 5)
    seed("setup_opened", "phone", 50, today - datetime.timedelta(days=60))
    phone, desktop = _report(board)["visits"][0]["cells"]
    assert phone == {"opened": "10", "left": "4", "share": "40%"}
    assert desktop == {"opened": "5", "left": "0", "share": "0%"}
