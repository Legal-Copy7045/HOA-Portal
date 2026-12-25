"""The go-live grace period (owner, 2026-12-01; ledger/go_live.py).

From the first to the last day the board records (cited rules
``golive.grace_start`` and ``golive.grace_end``), charges posted before the
first day get no late fee, no interest and no new collection notice,
reminder or policy step; charges posted from the first day follow the
normal rules; after the last day everything is normal again. Affected
owners see the date on My account and their statements."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from community import services as community
from community.models import GoverningRule
from community.services import CommunityError
from community.tests.factories import LotFactory, make_member
from core import features, pdf
from core.policy import SYSTEM
from ledger import accounting, collection_policy, go_live, interest, letters, services
from ledger.accounts import account_on
from ledger.models import CollectionLetter, CourtesyReminder, EntryKind

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
D = datetime.date
# A fixed day (First-pass quality 3): the root conftest's fixed_day fixture runs
# every test here on it, so no result follows the day the suite runs.
TODAY = FIXED_DAY = datetime.date(2026, 6, 15)
CITE = "Board resolution 2026-12 (test)"


def _rule(key, value, citation=CITE):
    community.set_rule(key=key, value=value, citation=citation, actor=SYSTEM)


def _grace(start, end):
    _rule("golive.grace_start", start.isoformat())
    _rule("golive.grace_end", end.isoformat())


@pytest.fixture
def w():
    board = make_member(board=True)
    held, fresh = LotFactory(), LotFactory()
    _rule("dues.monthly_cents", "4500")
    _rule("late_fee.cents", "2500")
    _rule("late_fee.grace_days", "15")
    return {
        "board": board,
        "held": held,
        "fresh": fresh,
        "owner": make_member(lots=[held]),
        "owner_b": make_member(lots=[fresh]),
    }


def _charge(lot, cents, on, desc="Opening balance from the old books"):
    return services.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=cents,
        description=desc,
        posted_on=on,
        actor=SYSTEM,
    )


# --- The setting ------------------------------------------------------------------------


def test_no_grace_period_until_both_days_are_recorded(w):
    assert go_live.window() is None and go_live.held_before() is None
    _rule("golive.grace_start", "2026-10-01")
    assert go_live.window() is None
    _rule("golive.grace_end", "12/31/2026")  # typed the US way, stored as a date
    assert GoverningRule.objects.get(key="golive.grace_end").value == "2026-12-31"
    assert go_live.window() == (D(2026, 10, 1), D(2026, 12, 31), CITE)
    assert go_live.held_before(D(2026, 11, 1)) == D(2026, 10, 1)
    assert go_live.held_before(D(2027, 1, 1)) is None
    assert go_live.held_before(D(2026, 9, 30)) is None


def test_an_end_before_the_start_is_no_grace_period(w):
    _grace(D(2026, 10, 1), D(2026, 9, 1))
    assert go_live.window() is None


def test_each_day_needs_the_board_resolution_as_citation(w):
    with pytest.raises(CommunityError, match="citation"):
        community.set_rule(key="golive.grace_start", value="2026-10-01", actor=w["board"])
    with pytest.raises(CommunityError, match="date"):
        community.set_rule(key="golive.grace_start", value="soon", citation=CITE, actor=w["board"])
    community.set_rule(
        key="golive.grace_start", value="2026-10-01", citation=CITE, actor=w["board"]
    )
    event = AuditEvent.objects.filter(action="community.rule_changed").latest("id")
    assert event.metadata == {"key": "golive.grace_start", "has_citation": True}


def test_owners_and_the_manager_cannot_set_it(w, client):
    from community.models import Role

    manager = make_member(roles=[Role.MANAGER])
    for who in (w["owner"], manager):
        with pytest.raises(PermissionDenied):
            community.set_rule(key="golive.grace_end", value="2027-01-31", citation=CITE, actor=who)
    client.force_login(w["owner"])
    response = client.post(
        reverse("community_rule_save"),
        {"key": "golive.grace_end", "value": "2027-01-31", "citation": CITE},
    )
    assert response.status_code == 403
    assert not GoverningRule.objects.filter(key="golive.grace_end").exists()


def test_it_is_on_the_setup_wizards_collections_step(w, client):
    from community import setup

    keys = [s.key for s in setup.rules_for("collections")]
    assert "golive.grace_start" in keys and "golive.grace_end" in keys
    client.force_login(w["board"])
    page = client.get(reverse("setup_step", args=["collections"])).content.decode()
    assert 'name="golive-grace_start__value"' in page and 'type="date"' in page
    settings_page = client.get(reverse("community_settings")).content.decode()
    assert "Go-live grace period: last day" in settings_page


def test_the_wizard_saves_the_dates_with_their_citation(w, client):
    from community import setup
    from community.tests.test_setup_wizard import rule_data, save

    client.force_login(w["board"])
    data = rule_data(
        *[s.key for s in setup.rules_for("collections")],
        **{
            "golive-grace_start__value": "2026-11-01",
            "golive-grace_start__citation": CITE,
            "golive-grace_end__value": "2027-01-31",
            "golive-grace_end__citation": CITE,
        },
    )
    save(client, "collections", data)
    assert go_live.window() == (D(2026, 11, 1), D(2027, 1, 31), CITE)


# --- Late fees ---------------------------------------------------------------------------


def _late(month, on):
    return {r["lot"] for r in services.late_fee_candidates(year=2026, month=month, on=on)}


def test_late_fees_skip_dues_owed_before_the_start_but_not_new_dues(w):
    for month in (9, 10):
        services.post_monthly_assessments(year=2026, month=month, actor=SYSTEM)
    lots = {w["held"], w["fresh"]}
    # Before any grace period: September's dues are late on October 20.
    assert _late(9, D(2026, 10, 20)) == lots
    _grace(D(2026, 10, 1), D(2026, 12, 31))
    assert services.late_fee_candidates(year=2026, month=9, on=D(2026, 10, 20)) == []
    # October's dues were posted on the first day: normal rules.
    assert _late(10, D(2026, 10, 20)) == lots
    assert services.post_late_fees(year=2026, month=9, actor=w["board"], on=D(2026, 10, 20)) == 0
    # After the last day, the opening balance follows the normal rules again.
    assert _late(9, D(2027, 1, 2)) == lots


# --- Interest ----------------------------------------------------------------------------


def test_interest_leaves_out_the_held_balance_but_not_new_charges(w):
    features.set_feature("overdue_interest", True, actor=SYSTEM)
    _rule("interest.annual_rate_bp", "1200", "Declaration §9.2 (test)")
    _rule("interest.grace_days", "0")
    for month in (9, 10):
        services.post_monthly_assessments(year=2026, month=month, actor=SYSTEM)
    policy = interest.current_policy()
    lot = w["held"]
    on = D(2026, 11, 15)
    account = account_on(lot.pk, on)
    assert interest.principal_for(lot.pk, account, on, policy) == 9000
    _grace(D(2026, 10, 1), D(2026, 12, 31))
    assert interest.principal_for(lot.pk, account, on, policy) == 4500  # October only
    assert interest.principal_for(lot.pk, account, D(2027, 1, 15), policy) == 9000


# --- Collection notices and steps --------------------------------------------------------


@pytest.fixture
def held_today(w):
    """An opening balance owed before a grace period running today."""
    _charge(w["held"], 30000, TODAY - datetime.timedelta(days=90))
    _rule("collections.first_notice_days", "1", "Collection policy (test)")
    _grace(TODAY - datetime.timedelta(days=10), TODAY + datetime.timedelta(days=60))
    return w


def test_the_policy_timeline_pauses_a_held_opening_balance(held_today):
    w = held_today
    t = collection_policy.timeline(w["held"])
    assert t.paused and not t.next_key
    assert t.status.startswith("Paused: go-live grace period until")
    assert t.past_due_cents == 30000
    with pytest.raises(collection_policy.CollectionPolicyError):
        collection_policy.take_step(w["held"], collection_policy.FIRST, actor=w["board"])
    with pytest.raises(collection_policy.CollectionPolicyError, match="grace period"):
        collection_policy.send_reminder(w["held"], actor=w["board"])


def test_a_new_charge_past_due_still_gets_its_step(held_today):
    w = held_today
    _charge(w["held"], 5000, TODAY - datetime.timedelta(days=5), "Gate repair share")
    t = collection_policy.timeline(w["held"])
    # Payments pay the oldest charge first, so the new charge is open in full.
    assert t.past_due_cents == 5000 and t.next_key == collection_policy.FIRST
    assert t.since == TODAY - datetime.timedelta(days=5)


def test_no_new_notice_letter_for_a_held_balance_only(held_today):
    w = held_today
    case = services.open_case(lot=w["held"], actor=w["board"])
    with pytest.raises(accounting.AccountingError, match="grace period"):
        accounting.generate_case_letter(case, actor=w["board"])
    assert not CollectionLetter.objects.unscoped("t").filter(case=case).exists()
    # Once the grace period has ended, the notice goes out as usual.
    _grace(TODAY - datetime.timedelta(days=40), TODAY - datetime.timedelta(days=1))
    _data, kind = accounting.generate_case_letter(case, actor=w["board"])
    assert kind == "first"


def test_courtesy_reminders_skip_a_held_balance(held_today):
    w = held_today
    _rule("collections.courtesy_reminder_day", "1")
    _charge(w["fresh"], 5000, TODAY - datetime.timedelta(days=5), "Gate repair share")
    mail.outbox.clear()
    assert accounting.send_courtesy_reminders(today=TODAY) == 1
    assert set(CourtesyReminder.objects.unscoped("t").values_list("lot_id", flat=True)) == {
        w["fresh"].pk
    }


def test_letters_and_reminders_ask_only_for_what_is_not_held(
    held_today, django_capture_on_commit_callbacks
):
    """Release 0.166 review SIR-501: they asked for the held opening balance too."""
    from core.tests.pdftext import pdf_text

    w = held_today
    _charge(w["held"], 5000, TODAY - datetime.timedelta(days=5), "Gate repair share")
    assert services.paper_letter_values(w["held"])["amount"] == "$50.00"
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        collection_policy.send_reminder(w["held"], actor=w["board"])
    assert "$50.00 past due" in mail.outbox[0].body and "$350.00" not in mail.outbox[0].body
    case = services.open_case(lot=w["held"], actor=w["board"])
    data, _kind = accounting.generate_case_letter(case, actor=w["board"])
    assert CollectionLetter.objects.unscoped("t").get(case=case).amount_cents == 5000
    assert "$50.00" in pdf_text(data)


def test_the_referral_packet_names_the_held_balance_apart(held_today):
    """Release 0.166 review SIR-514: the amount beside the notices is the one they ask for."""
    from core.tests.pdftext import pdf_text

    w = held_today
    case = services.open_case(lot=w["held"], actor=w["board"])
    text = " ".join(pdf_text(collection_policy.referral_packet_pdf(case)).split())
    assert "Held for the go-live period" in text  # whichever charges it covers (SIR-541)
    assert "Amount past due: $0.00" in text  # everything is held (SIR-521)
    assert "not in the amount past due: $300.00" in text
    _charge(w["held"], 5000, TODAY - datetime.timedelta(days=5), "Gate repair share")
    text = " ".join(pdf_text(collection_policy.referral_packet_pdf(case)).split())
    assert "Amount past due: $50.00" in text
    assert "not in the amount past due: $300.00" in text


def test_the_courtesy_reminder_asks_only_for_what_is_not_held(held_today):
    """Release 0.166 review SIR-501."""
    w = held_today
    _charge(w["held"], 5000, TODAY - datetime.timedelta(days=5), "Gate repair share")
    _rule("collections.courtesy_reminder_day", "1")
    accounting.send_courtesy_reminders(today=TODAY)
    assert CourtesyReminder.objects.unscoped("t").get(lot=w["held"]).amount_cents == 5000


# --- What owners see ---------------------------------------------------------------------


def _text(paras) -> str:
    out = []
    for _style, t in paras:
        if isinstance(t, pdf.Letterhead):
            t = t.name
        out += list(t.caption) if isinstance(t, pdf.QrBlock) else [str(t)]
    return "\n".join(out).replace("**", "")


def test_affected_owners_see_the_date_on_my_account_and_statements(held_today, client):
    w = held_today
    end = TODAY + datetime.timedelta(days=60)
    words = f"No late fees on your opening balance until {end:%B} {end.day}, {end.year}"
    client.force_login(w["owner"])
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="grace-line"' in page and words in page
    assert words in _text(letters.statement_paragraphs(w["held"])[0])
    # An owner with nothing owed from before sees no line.
    client.force_login(w["owner_b"])
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="grace-line"' not in page
    assert "opening balance" not in _text(letters.statement_paragraphs(w["fresh"])[0])


def test_the_line_goes_once_the_held_balance_is_paid(held_today, client):
    w = held_today
    services.record_payment(lot=w["held"], amount_cents=30000, received_on=TODAY, actor=w["board"])
    assert go_live.owner_line(w["held"].pk) == ""


def test_cross_owner_my_account_unchanged(held_today, client):
    w = held_today
    client.force_login(w["owner_b"])
    assert client.get(reverse("my_statement_pdf", args=[w["held"].pk])).status_code == 404
    assert client.get(reverse("my_account") + f"?home={w['held'].pk}").status_code in (200, 404)
    page = client.get(reverse("my_account")).content.decode()
    assert "$300.00" not in page


def test_statement_email_carries_the_line(held_today):
    from community.models import Account
    from community.terms import charge_term
    from core.scoping import system_access
    from ledger import statement_email
    from ledger.accounts import current_account_id

    w = held_today
    with system_access("t"):
        account = Account.objects.get(pk=current_account_id(w["held"].pk))
    body = statement_email._body(
        account,
        year=TODAY.year,
        month=TODAY.month,
        term=charge_term(),
        line=statement_email.MonthLine("Please pay.", 30000, 30000),
        may_pay=True,
        pay_url="",
    )
    assert "No late fees on your opening balance until" in body


# --- Covering every charge (golive.grace_all_charges, owner 2026-12-18) -------------------


def _all(value="true"):
    _rule("golive.grace_all_charges", value)


def test_covering_every_charge_needs_the_board_resolution(w):
    with pytest.raises(CommunityError, match="citation"):
        community.set_rule(key="golive.grace_all_charges", value="true", actor=w["board"])
    from community.models import Role

    with pytest.raises(PermissionDenied):
        community.set_rule(
            key="golive.grace_all_charges",
            value="true",
            citation=CITE,
            actor=make_member(roles=[Role.MANAGER]),
        )
    assert not go_live.covers_all()
    community.set_rule(
        key="golive.grace_all_charges", value="true", citation=CITE, actor=w["board"]
    )
    assert go_live.covers_all()
    event = AuditEvent.objects.filter(action="community.rule_changed").latest("id")
    assert event.metadata == {"key": "golive.grace_all_charges", "has_citation": True}


def test_it_is_on_the_collections_step_too(w):
    from community import setup

    assert "golive.grace_all_charges" in [s.key for s in setup.rules_for("collections")]


def test_every_charge_is_held_while_it_runs(w):
    _grace(D(2026, 10, 1), D(2026, 11, 30))
    _all()
    assert go_live.held_before(D(2026, 10, 15)) == D(2026, 12, 1)
    assert go_live.is_held(D(2026, 11, 1), D(2026, 11, 20))
    assert go_live.held_before(D(2026, 12, 1)) is None
    _all("false")
    assert go_live.held_before(D(2026, 10, 15)) == D(2026, 10, 1)


def test_no_late_fee_for_months_that_fall_late_inside_it(w):
    for month in (10, 11, 12):
        services.post_monthly_assessments(year=2026, month=month, actor=SYSTEM)
    lots = {w["held"], w["fresh"]}
    _grace(D(2026, 10, 1), D(2026, 11, 30))
    _all()
    # October's and November's dues fell late inside the period: no late fee,
    # not on the day and not after it ends.
    assert services.late_fee_candidates(year=2026, month=10, on=D(2026, 10, 20)) == []
    assert services.late_fee_candidates(year=2026, month=11, on=D(2026, 11, 20)) == []
    assert services.late_fee_candidates(year=2026, month=10, on=D(2026, 12, 20)) == []
    assert services.post_late_fees(year=2026, month=11, actor=w["board"], on=D(2026, 12, 2)) == 0
    # December's dues fall late after it: the normal rules.
    assert _late(12, D(2026, 12, 20)) == lots
    # Only opening balances held: October's dues get their fee as before.
    _all("false")
    assert _late(10, D(2026, 10, 20)) == lots


def test_special_assessment_installments_inside_it_get_no_late_fee(w):
    from ledger import special_assessments as sa

    _grace(D(2026, 10, 1), D(2026, 11, 30))
    _all()
    entry = _charge(w["held"], 10000, D(2026, 10, 1), "Installment")
    assert go_live.late_fee_waived(entry.posted_on, D(2026, 10, 17), D(2026, 12, 20))
    assert not go_live.late_fee_waived(D(2026, 12, 1), D(2026, 12, 17), D(2026, 12, 20))
    assert sa.late_fee_candidates(D(2026, 10, 20)) == []


def test_no_interest_on_new_charges_while_it_runs(w):
    features.set_feature("overdue_interest", True, actor=SYSTEM)
    _rule("interest.annual_rate_bp", "1200", "Declaration §9.2 (test)")
    _rule("interest.grace_days", "0")
    for month in (9, 10):
        services.post_monthly_assessments(year=2026, month=month, actor=SYSTEM)
    policy = interest.current_policy()
    lot = w["held"]
    on = D(2026, 11, 15)
    account = account_on(lot.pk, on)
    _grace(D(2026, 10, 1), D(2026, 11, 30))
    _all()
    assert interest.principal_for(lot.pk, account, on, policy) == 0
    assert interest.principal_for(lot.pk, account, D(2026, 12, 15), policy) == 9000


@pytest.fixture
def all_today(w):
    """A grace period covering every charge, running today, with a charge
    posted inside it and now past due."""
    _rule("collections.first_notice_days", "1", "Collection policy (test)")
    _grace(TODAY - datetime.timedelta(days=10), TODAY + datetime.timedelta(days=50))
    _all()
    _charge(w["held"], 5000, TODAY - datetime.timedelta(days=5), "Gate repair share")
    return w


def test_new_charges_get_no_reminder_step_or_notice(all_today):
    w = all_today
    t = collection_policy.timeline(w["held"])
    assert t.paused and not t.next_key
    assert t.status.startswith("Paused: go-live grace period until")
    with pytest.raises(collection_policy.CollectionPolicyError, match="every balance"):
        collection_policy.send_reminder(w["held"], actor=w["board"])
    case = services.open_case(lot=w["held"], actor=w["board"])
    with pytest.raises(accounting.AccountingError, match="every balance"):
        accounting.generate_case_letter(case, actor=w["board"])
    _rule("collections.courtesy_reminder_day", "1")
    mail.outbox.clear()
    assert accounting.send_courtesy_reminders(today=TODAY) == 0
    assert not CourtesyReminder.objects.unscoped("t").exists()


def test_every_owner_sees_the_line(all_today, client):
    w = all_today
    end = TODAY + datetime.timedelta(days=50)
    words = f"No late fees until {end:%B} {end.day}, {end.year}"
    for who, lot in ((w["owner"], w["held"]), (w["owner_b"], w["fresh"])):
        client.force_login(who)
        page = client.get(reverse("my_account")).content.decode()
        assert 'data-testid="grace-line"' in page and words in page
        assert words in _text(letters.statement_paragraphs(lot)[0])
    assert "opening balance" not in go_live.owner_line(w["held"].pk)


def test_after_the_last_day_the_normal_rules_return(all_today):
    w = all_today
    _grace(TODAY - datetime.timedelta(days=40), TODAY - datetime.timedelta(days=1))
    assert go_live.owner_line(w["held"].pk) == ""
    t = collection_policy.timeline(w["held"])
    assert t.next_key == collection_policy.FIRST


def test_a_charge_posted_today_is_not_counted_as_held_past_due(w):
    """0.139.0 review BUG-003: with every charge held, the collections figure
    counts only charges already past due, not today's dues."""
    _grace(D(2026, 10, 1), D(2026, 11, 30))
    _all()
    _charge(w["held"], 4500, D(2026, 11, 1), "November dues")
    assert go_live.held_cents(w["held"].pk, D(2026, 11, 1)) == 0
    assert go_live.held_cents(w["held"].pk, D(2026, 11, 2)) == 4500


def test_held_amount_and_day_come_from_one_reading(all_today, monkeypatch):
    """#510: a payment between two readings left an amount without its day."""
    from ledger import allocation

    w = all_today
    _grace(TODAY - datetime.timedelta(days=5), TODAY + datetime.timedelta(days=30))
    _all()
    lot = w["held"].pk
    read, real = [], allocation.state_as_of
    monkeypatch.setattr(
        allocation, "state_as_of", lambda *a, **kw: read.append(1) or real(*a, **kw)
    )
    held, soonest = go_live.held_now(lot, TODAY)
    assert held > 0 and soonest is not None and len(read) == 1
    owed, kept, _since = go_live.past_due_parts(lot)
    assert len(read) == 2
    assert (held, soonest) == (go_live.held_cents(lot, TODAY), go_live.soonest_held(lot, TODAY))
    assert owed == go_live.past_due_not_held(lot, TODAY) and kept == held
    assert owed + kept == services.past_due(lot, TODAY)


# --- Formal notices count from the end of the grace period (#655, D-PRACTICE-YEAR) -----------


def _policy():
    for key, value in (("reminder", "15"), ("first_notice", "30"), ("second_notice", "60")):
        _rule(f"collections.{key}_days", value, "Collection policy (test)")


def _ended(days_ago=10):
    _grace(TODAY - datetime.timedelta(days=70), TODAY - datetime.timedelta(days=days_ago))


def test_notice_days_start_when_the_grace_period_ends(w):
    _rule("collections.first_notice_days", "30", "Collection policy (test)")
    _ended()
    _all()
    _charge(w["held"], 5000, TODAY - datetime.timedelta(days=60))
    t = collection_policy.timeline(w["held"])
    start = TODAY - datetime.timedelta(days=9)
    assert t.since == TODAY - datetime.timedelta(days=60) and t.days_past_due == 60
    assert t.next_key == collection_policy.FIRST and not t.due
    assert t.due_on == start + datetime.timedelta(days=30)
    assert t.counted_from == start and "when the go-live period ended" in t.counted_words
    with pytest.raises(collection_policy.CollectionPolicyError):
        collection_policy.take_step(w["held"], collection_policy.FIRST, actor=w["board"])


def test_an_opening_balance_counts_from_the_end_too(w):
    _rule("collections.first_notice_days", "30", "Collection policy (test)")
    _ended()
    _charge(w["held"], 30000, TODAY - datetime.timedelta(days=200))
    t = collection_policy.timeline(w["held"])
    assert t.due_on == TODAY + datetime.timedelta(days=21)


def test_a_charge_the_grace_period_never_held_counts_from_its_own_day(w):
    _rule("collections.first_notice_days", "30", "Collection policy (test)")
    _ended()  # opening balances only
    _charge(w["held"], 5000, TODAY - datetime.timedelta(days=60))
    _charge(w["fresh"], 5000, TODAY - datetime.timedelta(days=4))
    t = collection_policy.timeline(w["held"])
    assert t.due and t.counted_from is None
    fresh = collection_policy.timeline(w["fresh"])
    assert fresh.due_on == TODAY + datetime.timedelta(days=26) and fresh.counted_from is None


def test_the_friendly_reminder_still_goes_soon_after_the_grace_period(w):
    _policy()
    _ended(1)
    _all()
    _charge(w["held"], 5000, TODAY - datetime.timedelta(days=60))
    t = collection_policy.timeline(w["held"])
    assert t.next_key == collection_policy.REMINDER and t.due and t.counted_from is None


def test_the_wait_for_the_first_portal_charge_counts_the_same(w):
    _rule("collections.first_notice_days", "30", "Collection policy (test)")
    _rule("golive.first_charge_on", (TODAY - datetime.timedelta(days=5)).isoformat())
    _charge(w["held"], 30000, TODAY - datetime.timedelta(days=100))
    t = collection_policy.timeline(w["held"])
    assert t.counted_from == TODAY - datetime.timedelta(days=5)


def test_no_grace_period_counts_from_the_charge(w):
    assert go_live.notices_count_from(D(2026, 5, 1), TODAY) == D(2026, 5, 1)


def test_a_home_already_given_notice_by_the_old_manager_keeps_its_place(w, monkeypatch):
    """D169: its next notice waits the notice period after the last one, not the grace."""
    from ledger import carried_stage

    _rule("collections.first_notice_days", "30", "Collection policy (test)")
    _rule("collections.second_notice_days", "60", "Collection policy (test)")
    _ended()
    _charge(w["held"], 30000, TODAY - datetime.timedelta(days=200))
    monkeypatch.setattr(
        carried_stage,
        "letters_sent",
        lambda rec: {"first": TODAY - datetime.timedelta(days=100)},
    )
    t = collection_policy.timeline(w["held"])
    assert t.next_key == collection_policy.SECOND and t.due and t.counted_from is None


def test_a_former_owners_notices_count_the_same(w):
    from community.models import Account
    from core.scoping import system_access
    from ledger import former_owners

    _rule("collections.first_notice_days", "30", "Collection policy (test)")
    _ended()
    _charge(w["held"], 30000, TODAY - datetime.timedelta(days=200))
    community.transfer_lot(
        w["held"],
        new_owners=[make_member().person],
        transfer_date=TODAY - datetime.timedelta(days=1),
        actor=SYSTEM,
    )
    with system_access("t"):
        account = Account.objects.filter(lot=w["held"], closed_on__isnull=False).get()
    s = former_owners.standing(account, TODAY)
    assert s.next_key == "first" and s.due_on == TODAY + datetime.timedelta(days=21)


def test_the_collections_page_says_where_the_days_start(w, client):
    _rule("collections.first_notice_days", "30", "Collection policy (test)")
    _ended()
    _charge(w["held"], 30000, TODAY - datetime.timedelta(days=200))
    client.force_login(w["board"])
    page = client.get(reverse("collections")).content.decode()
    assert "when the go-live period ended" in page


@pytest.mark.parametrize("minimum, waits", [("", False), ("10000", True)])
def test_a_small_charge_in_the_period_starts_no_notice_for_the_opening_balance(w, minimum, waits):
    """Below the policy's minimum it doesn't count; at or above it, it starts its own."""
    _rule("collections.first_notice_days", "30", "Collection policy (test)")
    if minimum:
        _rule("collections.min_balance_cents", minimum, "Collection policy (test)")
    _ended()  # opening balances only
    _charge(w["held"], 30000, TODAY - datetime.timedelta(days=200))
    _charge(w["held"], 4000, TODAY - datetime.timedelta(days=40), "Gate repair share")
    t = collection_policy.timeline(w["held"])
    assert t.past_due_cents == 34000
    if waits:
        assert not t.due and t.due_on == TODAY + datetime.timedelta(days=21)
        assert t.counted_from == TODAY - datetime.timedelta(days=9)
    else:
        assert t.due and t.counted_from is None and t.counted_words == ""
