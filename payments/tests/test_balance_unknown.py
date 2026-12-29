"""Before the opening balances are loaded the portal states no balance in writing
(D-BALANCE-UNKNOWN, go-live rehearsal 2026-12-27). Fictional data only."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import Account
from community.terms import charge_term
from community.tests.factories import make_member
from community.tests.test_transfer_flow import BUYER_EMAIL, _consent, _walk
from community.tests.test_transfer_flow import w as sale  # noqa: F401
from core import pdf_check
from core.models import DelayedAction, DelayedActionEvent
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import letters, opening_import, resale, services, statement_email, statement_send
from ledger.models import EntryKind
from ledger.tests.test_opening_import import _csv, fresh
from ledger.tests.test_opening_import import w as balances  # noqa: F401
from ledger.tests.test_payoff_page import _ask, _rules_before_0870, home  # noqa: F401
from ledger.tests.test_payoff_page import w as home_w  # noqa: F401
from payments import opening_hold

pytestmark = pytest.mark.django_db
CITE = "Board resolution 2027-02 (test)"


def _rule(key, value):
    community.set_rule(key=key, value=value, citation=CITE, actor=SYSTEM)


def _first_charge_ahead():
    _rule("golive.first_charge_on", f"{timezone.localdate() + datetime.timedelta(days=30)}")


def test_the_balance_is_unknown_until_loaded_or_recorded_as_none(sale):  # noqa: F811
    lot = sale["lot"].pk
    assert not opening_hold.balance_unknown(lot)  # no first charge on record, not live
    _first_charge_ahead()
    assert opening_hold.balance_unknown(lot)
    _rule("golive.no_opening_balances", "true")
    assert not opening_hold.balance_unknown(lot)


def test_the_front_page_does_not_say_nothing_is_due_before_that(sale, client):  # noqa: F811
    """Release review SIR-001 and SIR-502: as the statements and the assistant's balance."""
    from community import assistant_mine
    from core import dashboard_zones as zones

    lot, owner = sale["lot"], sale["seller"]
    homes = [{"lot": lot, "balance": 0, "next": None, "pay_now": "", "pay_ahead": ""}]
    [row] = zones.owner_balances(owner, homes, [])
    assert row["headline"] == "$0.00: nothing due."
    _first_charge_ahead()
    [row] = zones.owner_balances(owner, homes, [])
    assert row["headline"] == "$0.00 due through the portal."
    assert "Older balances aren't loaded yet." in row["line"]
    said = " ".join(line.text for line in assistant_mine._next_payment(owner, None).lines)
    assert "Nothing is owed and" not in said


def test_a_live_portal_without_a_first_charge_date_does_not_know_it(sale, settings):  # noqa: F811
    settings.DEPLOYMENT_STAGE = settings.ENVIRONMENT = "production"
    settings.SEED_DEMO_ALLOWED = False
    settings.EMAIL_REDIRECT_ALL_TO = ""
    lot = sale["lot"].pk
    assert opening_hold.balance_unknown(lot)
    _rule("dues.monthly_cents", "4000")  # a month posted by hand loads no old balance
    today = timezone.localdate()
    services.post_monthly_assessments(year=today.year, month=today.month, actor=sale["board"])
    assert opening_hold.balance_unknown(lot)
    _rule("golive.no_opening_balances", "true")
    assert not opening_hold.balance_unknown(lot)


def test_the_sellers_notice_states_no_balance(
    client,
    sale,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    _consent(sale["seller_person"])
    _first_charge_ahead()
    review, _ = _walk(
        client, sale, owners=[BUYER_EMAIL], capture=django_capture_on_commit_callbacks
    )
    assert "transfer-balance-unknown" in review
    (notice,) = [m for m in mail.outbox if m.to == [sale["seller"].email]]
    assert "nothing is owed" not in notice.body and not notice.attachments
    assert "doesn't state your balance" in notice.body
    lot = sale["lot"].pk
    done = client.get(reverse("lot_transfer_done", args=[lot])).content.decode()
    assert "done-statement" not in done
    assert not [m for m in mail.outbox if "settlement statement" in m.body.lower()]
    assert client.get(reverse("lot_transfer_statement", args=[lot])).status_code == 404
    # Said in My history too.
    client.force_login(sale["seller"])
    page = client.get(reverse("my_history")).content.decode()
    assert "Nothing is owed" not in page and "from before the portal aren" in page


def test_no_payoff_page_or_certificate_says_nothing_is_owed(home):  # noqa: F811
    obj = _ask(home)
    assert resale.BALANCE_FIRST not in resale.issue_problems(obj)
    _first_charge_ahead()
    assert resale.BALANCE_FIRST in resale.issue_problems(obj)
    _rule("golive.no_opening_balances", "true")
    assert resale.BALANCE_FIRST not in resale.issue_problems(obj)


def test_an_account_statement_says_that_old_balances_are_missing(sale):  # noqa: F811
    def words():
        paras, _ = letters.statement_paragraphs(sale["lot"])
        return " ".join(str(p) for p in paras)

    assert "Nothing to pay. Thank you." in words()
    _first_charge_ahead()
    assert "Nothing to pay. Thank you." not in words()
    assert "aren't loaded yet" in words()


def test_a_home_left_out_of_the_load_stays_unknown(sale, monkeypatch):  # noqa: F811
    lot, other = sale["lot"].pk, sale["other"].pk
    monkeypatch.setattr(opening_import, "loaded_lot_ids", lambda: {other})
    monkeypatch.setattr(opening_hold, "_listed_lot_ids", lambda: {lot, other})
    assert opening_hold.balance_unknown(lot)
    assert not opening_hold.balance_unknown(other)


def _loaded(lots, *, ahead=False):
    """Opening balances posted for ``lots`` from one file: the entries, by home."""
    action = DelayedAction.objects.create(
        kind=opening_import.KIND,
        delay_hours=0,
        payload={"lines": [[lot.pk, 90_000, 0] for lot in lots], "own_left_out": []},
    )
    DelayedActionEvent.objects.create(action=action, kind="applied")
    return [
        (services.post_credit if ahead else services.post_charge)(
            lot=lot,
            amount_cents=90_000,
            description=opening_import.WORDS,
            posted_on=timezone.localdate(),
            actor=SYSTEM,
            reference=f"{opening_import.REF_PREFIX}{action.pk}",
            **({} if ahead else {"kind": EntryKind.OTHER_CHARGE}),
        )
        for lot in lots
    ]


def test_one_homes_reversed_balance_is_unknown_until_it_is_settled(sale):  # noqa: F811
    """Release review SIR-501: it counted as loaded, so a certificate could say nothing is
    owed. The board loads it again, or says that nothing is left to load."""
    _first_charge_ahead()
    lot, other = sale["lot"], sale["other"]
    entry, _other = _loaded([lot, other])
    assert not opening_hold.balance_unknown(lot.pk)
    services.reverse_entry(entry, reason="Typed wrong", actor=sale["board"])
    assert opening_hold.balance_unknown(lot.pk) and not opening_hold.balance_unknown(other.pk)
    assert lot.pk not in opening_hold.waiting_lot_ids()  # automatic payments go on as before
    assert "Community settings" in resale.BALANCE_FIRST and "none left" in resale.BALANCE_FIRST
    _rule("golive.no_opening_balances", "true")  # that home had none after all
    assert not opening_hold.balance_unknown(lot.pk)
    _rule("golive.no_opening_balances", "false")
    _loaded([lot])
    assert not opening_hold.balance_unknown(lot.pk)


def test_a_balance_moved_with_a_sale_still_counts_as_loaded(sale):  # noqa: F811
    _first_charge_ahead()
    lot = sale["lot"]
    (entry,) = _loaded([lot], ahead=True)
    community.transfer_lot(
        lot,
        new_owners=[make_member().person],
        transfer_date=timezone.localdate(),
        actor=SYSTEM,
    )
    with system_access("t"):
        assert entry.reversed_by  # posted on the day of the sale: it goes with the home
    assert not opening_hold.balance_unknown(lot.pk)


@pytest.mark.usefixtures("fixed_day")
def test_no_file_is_sent_while_there_are_none_to_load(balances):  # noqa: F811
    """Release review SIR-504: the setting stayed, and the homes left out counted as known."""
    as_of = timezone.localdate() - datetime.timedelta(days=1)
    checked = opening_import.check(_csv(balances), as_of=as_of)
    lines = opening_import.lines_of(checked)
    _rule("golive.no_opening_balances", "true")
    again = opening_import.check(_csv(balances), as_of=as_of)
    assert not again.ok and "Change that setting back first" in again.problems[0]
    a = balances["a"]

    def send():
        return opening_import.send(
            actor=a, request=fresh(a), lines=lines, as_of=as_of, citation=CITE
        )

    with pytest.raises(opening_import.ImportError_, match="no opening balances to load"):
        send()
    assert opening_import.pending() is None
    _rule("golive.no_opening_balances", "false")
    assert send() == opening_import.pending()


@pytest.mark.parametrize("cents", [0, -4_500])
def test_every_statement_says_that_old_balances_are_missing(sale, cents):  # noqa: F811
    """Release review SIR-003 and SIR-502: the monthly email and a mailed statement for a
    period still said "Nothing to pay"."""
    lot = sale["lot"]
    if cents:
        services.post_credit(
            lot=lot, amount_cents=-cents, description="Paid ahead (test)", actor=sale["board"]
        )
    with system_access("t"):
        account = Account.objects.select_related("lot").get(lot=lot, closed_on__isnull=True)
    mailed = letters.Mailed(names="Test Owner", address="1 Test Way", due=cents)

    def said() -> list[str]:
        when = {"year": timezone.localdate().year, "month": timezone.localdate().month}
        with system_access("t"):
            term = charge_term()
            line = statement_email.month_line(account, term=term, **when)
            email = statement_email._body(
                account, term=term, line=line, may_pay=True, pay_url="", **when
            )
            plan = statement_send.Plan(
                lot, account, "email", statement_send.CURRENT, timezone.localdate(), "today"
            )
            by_hand = statement_send._email_body(plan)
            letter = str(letters._mailed_summary(mailed, lot))
            paras, _ = letters.statement_paragraphs(lot)
        return [email, by_hand, letter, str(paras)]

    assert not any("through the portal" in x or "loaded yet" in x for x in said())
    _first_charge_ahead()
    email, by_hand, letter, pdf = said()
    assert all("aren't loaded yet" in x for x in (email, by_hand, pdf))
    for text in (email, letter, pdf):
        assert "Nothing to pay through the portal." in text and "Nothing to pay." not in text
    # The check of a finished statement looks for one of these on its first page.
    assert any(words in "Nothing to pay through the portal." for words in pdf_check.AMOUNT_WORDS)


@pytest.mark.parametrize("cents", [-4_500, 4_500])
def test_my_history_promises_no_refund_while_the_balance_is_unknown(client, sale, cents):  # noqa: F811
    """Release review SIR-503: the note showed only when the portal's balance was zero."""
    lot, before = sale["lot"], timezone.localdate() - datetime.timedelta(days=5)
    if cents < 0:
        with time_machine.travel(timezone.now() - datetime.timedelta(days=5)):
            services.post_credit(
                lot=lot,
                amount_cents=-cents,
                description="Paid ahead (test)",
                actor=sale["board"],
            )
    else:
        services.post_charge(
            lot=lot,
            kind=EntryKind.OTHER_CHARGE,
            amount_cents=cents,
            description="Key (test)",
            posted_on=before,
            actor=SYSTEM,
        )
    community.transfer_lot(
        lot,
        new_owners=[make_member().person],
        transfer_date=timezone.localdate(),
        actor=SYSTEM,
    )
    client.force_login(sale["seller"])

    def page():
        return client.get(reverse("my_history")).content.decode()

    known = page()
    assert "from before the portal aren" not in known
    assert ("The board refunds it" in known) is (cents < 0)
    _first_charge_ahead()
    unknown = page()
    assert "from before the portal aren" in unknown and "The board refunds it" not in unknown
    assert ("You still owe" in unknown) is (cents > 0)
