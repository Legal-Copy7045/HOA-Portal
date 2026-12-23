"""The collection stage carried over from the previous manager (D169).

Board only, own home refused, audited without personal data, append-only
(a correction is a new record with a reason); the timeline and the notice
letters continue from the stage (an owner past the first notice never gets
a "first notice"); "lien or attorney" gets no reminder, notice or step; the
grace period (D161) still holds the old balance; the register import carries
it as optional columns. All data is fictional."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import register_import as ri
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from ledger import accounting, carried_stage, services
from ledger import collection_policy as cp
from ledger.models import (
    AccountingSetup,
    CarriedCollectionStage,
    CarriedStage,
    CollectionLetter,
    CourtesyReminder,
    EntryKind,
    LetterKind,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
CITE = "Collection policy, Board resolution 2027-02 (demo)"
OLD = "Old company notice log, October (fictional)"
TODAY = timezone.localdate


def ago(days):
    return TODAY() - datetime.timedelta(days=days)


def _policy(board, **days):
    values = {"reminder": 15, "first_notice": 30, "second_notice": 60, "final_notice": 90}
    values.update(days)
    for key, value in values.items():
        community.set_rule(
            key=f"collections.{key}_days",
            value="" if value is None else str(value),
            citation=CITE,
            actor=board,
        )


def _books_start(day):
    setup = AccountingSetup.get()
    setup.opening_cash_on = day
    setup.opening_cash_cents = 100000
    setup.save()


@pytest.fixture
def w():
    board = make_member(board=True)
    lot_a = LotFactory(street_address="1 Alpha Way")
    lot_b = LotFactory(street_address="2 Bravo Way")
    _books_start(ago(10))
    return {
        "board": board,
        "board2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "lot_a": lot_a,
        "lot_b": lot_b,
        "owner_a": make_member(lots=[lot_a], email="owner-a@example.test"),
        "owner_b": make_member(lots=[lot_b], email="owner-b@example.test"),
    }


def _owe(lot, days, cents=15000):
    return services.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=cents,
        description="Opening balance from the old books (test)",
        posted_on=ago(days),
        actor=SYSTEM,
    )


def _carry(w, lot, stage, notice_days_ago=5, **kw):
    return carried_stage.record(
        lot,
        stage=stage,
        last_notice_on=ago(notice_days_ago) if notice_days_ago is not None else None,
        citation=OLD,
        actor=w["board"],
        **kw,
    )


# --- Recording -------------------------------------------------------------------------


def test_board_records_it_with_a_citation_and_a_date(w):
    with pytest.raises(carried_stage.CarriedStageError, match="Cite"):
        carried_stage.record(
            w["lot_a"], stage="first", last_notice_on=ago(5), citation=" ", actor=w["board"]
        )
    with pytest.raises(carried_stage.CarriedStageError, match="date of the last notice"):
        carried_stage.record(
            w["lot_a"], stage="second", last_notice_on=None, citation=OLD, actor=w["board"]
        )
    with pytest.raises(carried_stage.CarriedStageError, match="future"):
        _carry(w, w["lot_a"], "first", notice_days_ago=-3)
    rec = _carry(w, w["lot_a"], "first")
    assert rec.stage == CarriedStage.FIRST and rec.as_of == ago(10) and rec.citation == OLD
    # A reminder needs no date; "none" neither.
    assert _carry(w, w["lot_b"], "reminder", notice_days_ago=None).last_notice_on is None


def test_owners_and_the_manager_cannot_record_it(w):
    for who in (w["owner_a"], w["owner_b"], w["manager"]):
        with pytest.raises(PermissionDenied):
            carried_stage.record(
                w["lot_b"], stage="first", last_notice_on=ago(5), citation=OLD, actor=who
            )
    assert not CarriedCollectionStage.objects.unscoped("t").exists()


def test_own_home_is_refused(w):
    own = LotFactory(street_address="9 Own Way")
    member = make_member(board=True, lots=[own])
    with pytest.raises(carried_stage.CarriedStageError):
        carried_stage.record(own, stage="first", last_notice_on=ago(5), citation=OLD, actor=member)
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()


def test_audited_without_personal_data(w):
    _carry(w, w["lot_a"], "second")
    ev = AuditEvent.objects.get(action="collections.stage_carried_over")
    assert ev.metadata == {
        "lot_id": w["lot_a"].pk,
        "stage": "second",
        "correction": False,
        "source": "page",
    }
    text = str(ev.metadata)
    assert "Alpha" not in text and "owner-a" not in text and "Old company" not in text


def test_a_correction_is_a_new_record_with_a_reason(w):
    first = _carry(w, w["lot_a"], "first")
    with pytest.raises(carried_stage.CarriedStageError, match="why"):
        _carry(w, w["lot_a"], "second")
    second = _carry(w, w["lot_a"], "second", reason="The log shows a second notice")
    assert second.replaces_id == first.pk and second.reason
    assert carried_stage.in_force(w["lot_a"].pk) == second
    assert [r.pk for r in carried_stage.history(w["lot_a"].pk)] == [second.pk, first.pk]
    # The same stage again changes nothing.
    assert _carry(w, w["lot_a"], "second") is None
    with pytest.raises(AppendOnlyError):
        first.stage = "final"
        first.save()
    with pytest.raises(AppendOnlyError):
        first.delete()
    ev = AuditEvent.objects.filter(action="collections.stage_carried_over").latest("id")
    assert ev.metadata["correction"] is True


# --- What it changes -------------------------------------------------------------------


def test_past_the_first_notice_never_gets_a_first_notice(w):
    _policy(w["board"])
    _owe(w["lot_a"], 70)
    _carry(w, w["lot_a"], "first", notice_days_ago=20)
    t = cp.timeline(w["lot_a"])
    # Not the reminder, not the first notice: the second notice is next.
    assert t.next_key == cp.SECOND and t.carried is not None
    # The second notice comes the notice period after the old company's
    # first, and the policy's days (60 past due).
    assert t.due_on == ago(10)
    result = cp.take_step(w["lot_a"], cp.SECOND, actor=w["board"])
    letter = CollectionLetter.objects.unscoped("t").get(case=result.case)
    assert letter.kind == LetterKind.SECOND
    assert accounting.next_letter(result.case) == LetterKind.FINAL


def test_final_notice_carried_over_leaves_referral_to_the_board(w):
    _policy(w["board"], refer=120)
    _owe(w["lot_a"], 130)
    _carry(w, w["lot_a"], "final", notice_days_ago=30)
    t = cp.timeline(w["lot_a"])
    assert t.next_key == cp.REFER
    case = services.open_case(lot=w["lot_a"], actor=w["board"])
    assert accounting.next_letter(case) is None


def test_the_next_letter_waits_for_the_notice_period_after_the_old_notice(w):
    _owe(w["lot_a"], 70)
    _carry(w, w["lot_a"], "first", notice_days_ago=3)
    case = services.open_case(lot=w["lot_a"], actor=w["board"])
    assert accounting.next_letter(case) == LetterKind.SECOND
    assert accounting.letter_due_on(case) == ago(3) + datetime.timedelta(days=10)
    with pytest.raises(accounting.AccountingError, match="notice period"):
        accounting.generate_case_letter(case, actor=w["board"])


def test_with_the_attorney_gets_nothing_from_the_portal(w, client):
    _policy(w["board"])
    community.set_rule(
        key="collections.courtesy_reminder_day", value="1", citation=CITE, actor=w["board"]
    )
    _owe(w["lot_a"], 200)
    _carry(w, w["lot_a"], "attorney", notice_days_ago=40)
    t = cp.timeline(w["lot_a"])
    assert t.with_attorney and t.next_key == "" and "With the attorney" in t.status
    with pytest.raises(cp.CollectionPolicyError, match="attorney"):
        cp.send_reminder(w["lot_a"], actor=w["board"])
    case = services.open_case(lot=w["lot_a"], actor=w["board"])
    with pytest.raises(accounting.AccountingError, match="attorney"):
        accounting.generate_case_letter(case, actor=w["board"])
    mail.outbox.clear()
    accounting.send_courtesy_reminders(today=TODAY().replace(day=28))
    assert not CourtesyReminder.objects.unscoped("t").filter(lot=w["lot_a"]).exists()
    assert not [i for i in cp.my_items(w["board"]) if w["lot_a"].label in i.title]
    client.force_login(w["board"])
    html = client.get(reverse("collections")).content.decode()
    assert "With the attorney" in html


def test_it_ends_once_the_old_balance_is_paid(w):
    _policy(w["board"])
    _owe(w["lot_a"], 70)
    _carry(w, w["lot_a"], "second")
    assert carried_stage.applying(w["lot_a"].pk) is not None
    services.record_payment(
        lot=w["lot_a"], amount_cents=15000, received_on=ago(1), actor=w["board"]
    )
    assert carried_stage.applying(w["lot_a"].pk) is None
    _owe(w["lot_a"], 0)  # a new charge after the books start
    assert cp.timeline(w["lot_a"]).carried is None


def test_the_grace_period_still_holds_the_old_balance(w):
    _policy(w["board"])
    community.set_rule(
        key="golive.grace_start", value=ago(5).isoformat(), citation=CITE, actor=w["board"]
    )
    community.set_rule(
        key="golive.grace_end",
        value=(TODAY() + datetime.timedelta(days=30)).isoformat(),
        citation=CITE,
        actor=w["board"],
    )
    _owe(w["lot_a"], 70)
    _carry(w, w["lot_a"], "first", notice_days_ago=30)
    t = cp.timeline(w["lot_a"])
    assert t.paused and "grace" in t.status and t.next_key == ""


def test_a_new_owner_does_not_inherit_the_sellers_stage(w):
    _owe(w["lot_a"], 70)
    rec = _carry(w, w["lot_a"], "second")
    # Recorded for the account of today's owners; another account never matches.
    assert rec.account_id is not None
    from ledger.accounts import current_account_id

    assert rec.account_id == current_account_id(w["lot_a"].pk)
    with pytest.MonkeyPatch.context() as m:
        m.setattr("ledger.accounts.current_account_id", lambda lot_id: -1)
        assert carried_stage.applying(w["lot_a"].pk) is None


# --- The Collections page ----------------------------------------------------------------


def test_collections_page_lists_homes_with_an_opening_balance(w, client):
    _owe(w["lot_a"], 40)  # before the books start
    client.force_login(w["board"])
    html = client.get(reverse("collections")).content.decode()
    assert 'data-testid="carried-stages"' in html and f'id="carried-{w["lot_a"].pk}"' in html
    assert f'id="carried-{w["lot_b"].pk}"' not in html
    r = client.post(
        reverse("collection_carry_over", args=[w["lot_a"].pk]),
        {"stage": "second", "last_notice_on": ago(5).isoformat(), "citation": OLD},
    )
    assert r.status_code == 302
    rec = carried_stage.in_force(w["lot_a"].pk)
    assert rec.stage == "second" and rec.source == "page" and rec.recorded_by == w["board"]
    # The manager does not see the section and cannot post.
    client.force_login(w["manager"])
    assert 'data-testid="carried-stages"' not in client.get(reverse("collections")).content.decode()
    r = client.post(
        reverse("collection_carry_over", args=[w["lot_a"].pk]),
        {"stage": "final", "last_notice_on": ago(1).isoformat(), "citation": OLD},
    )
    assert r.status_code == 403


def test_owners_cannot_post_a_stage_for_any_home(w, client):
    _owe(w["lot_b"], 40)
    for who in (w["owner_a"], w["owner_b"]):
        client.force_login(who)
        r = client.post(
            reverse("collection_carry_over", args=[w["lot_b"].pk]),
            {"stage": "none", "citation": OLD},
        )
        assert r.status_code in (403, 404)
    assert not CarriedCollectionStage.objects.unscoped("t").exists()


# --- The register import -----------------------------------------------------------------

HEADER = (
    "lot,street_address,owner_name,owner_email,owner_since,ownership_type,"
    "collection_stage,last_notice_on,collection_citation"
)


def _sheet(rows: str):
    return ri.read_csv((HEADER + "\n" + rows).encode())


def test_import_carries_the_stage_over(w):
    lot = LotFactory(number=941, street_address="941 Fictional Lane")
    rows = (
        f"941,941 Fictional Lane,Pat Imaginary,pat.imaginary@example.com,2019-06-14,,"
        f"second notice,{ago(12).isoformat()},{OLD}\n"
    )
    result = ri.check(_sheet(rows), actor=w["board"])
    assert result.ok and result.counts()["stages"] == 1
    counts = ri.write(result, actor=w["board"])
    assert counts["stages"] == 1
    rec = carried_stage.in_force(lot.pk)
    assert rec.stage == "second" and rec.source == "import" and rec.last_notice_on == ago(12)
    # Importing again records nothing more.
    ri.write(ri.check(_sheet(rows), actor=w["board"]), actor=w["board"])
    assert CarriedCollectionStage.objects.unscoped("t").filter(lot=lot).count() == 1


@pytest.mark.parametrize(
    ("cells", "message"),
    [
        ("sometime,,x", "collection_stage must be one of"),
        ("first,,x", "last_notice_on is needed"),
        ("first,2026-13-01,x", "YYYY-MM-DD"),
        ("first,2020-01-01,", "collection_citation is needed"),
        (",2020-01-01,x", "need a collection_stage"),
    ],
)
def test_import_refuses_a_bad_stage(w, cells, message):
    rows = f"942,942 Fictional Lane,Sam Madeup,,2019-06-14,,{cells}\n"
    result = ri.check(_sheet(rows), actor=w["board"])
    assert not result.ok and any(message in p.message for p in result.problems)


def test_import_leaves_the_importers_own_home_for_another_board_member(w):
    from community.models import Person

    me = Person.objects.unscoped("t").get(user=w["board"]).email
    rows = f"943,943 Fictional Lane,Me Myself,{me},2019-06-14,,first,{ago(12).isoformat()},{OLD}\n"
    result = ri.check(_sheet(rows), actor=w["board"])
    assert result.counts()["stages"] == 0
    assert any("collection stage" in n.message for n in result.notes)


def test_template_has_the_optional_columns():
    assert ri.ALL_COLUMNS[-4:-1] == ["collection_stage", "last_notice_on", "collection_citation"]
    assert ri.ALL_COLUMNS[-1] == "delivery"  # D183
    assert b"collection_stage" in ri.template_csv()


def test_a_re_import_moves_the_stage_to_the_books_start(w, monkeypatch):
    """0.170 review SIR-6354: imported before the books had a start, it held for nobody."""
    from ledger.books import funds

    started = funds.books_start()
    monkeypatch.setattr(funds, "books_start", lambda: None)
    first = _carry(w, w["lot_a"], "first", source="import")
    monkeypatch.setattr(carried_stage, "day_zero", lambda: first.as_of + datetime.timedelta(1))
    assert _carry(w, w["lot_a"], "first", source="import") is None  # a day later, no start yet
    monkeypatch.undo()
    assert started != first.as_of
    again = _carry(w, w["lot_a"], "first", source="import")
    assert again is not None and again.as_of == started
    assert _carry(w, w["lot_a"], "first", source="import") is None


def test_an_unchanged_stage_saved_on_a_later_day_is_no_correction(w, monkeypatch):
    """0.170.0 review SIR-506: before the books start, day zero is today, so it moved."""
    from ledger import carried_stage

    first = _carry(w, w["lot_a"], "first")
    monkeypatch.setattr("ledger.books.funds.books_start", lambda: None)
    monkeypatch.setattr(carried_stage, "day_zero", lambda: first.as_of + datetime.timedelta(days=1))
    assert _carry(w, w["lot_a"], "first") is None


def test_the_same_stage_is_recorded_again_for_new_owners(w):
    """The sellers' record no longer applies to the buyers: asking again is not a repeat."""
    from community import services as community

    first = _carry(w, w["lot_a"], "first")
    assert _carry(w, w["lot_a"], "first") is None  # the same owners: nothing to change
    buyer = make_member()
    community.transfer_lot(
        w["lot_a"], new_owners=[buyer.person], transfer_date=TODAY(), actor=SYSTEM
    )
    assert _carry(w, w["lot_a"], "first", source="import") is None
    again = _carry(w, w["lot_a"], "first", reason="The buyers took the balance on")
    assert again is not None and again.account_id != first.account_id
