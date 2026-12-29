"""D-CHECK-ASKED: a page never hides an action, or tells someone to confirm it's
them, only because their passkey or app check has lapsed. The button shows, and
pressing it asks for the check and finishes the step (``core.fresh_resume``).

The scans below keep a new page from bringing the dead end back; the page tests
open the approval pages as the one who started the step, in initial setup mode,
with a lapsed check. Fictional data only."""

from __future__ import annotations

import datetime
import re
from pathlib import Path

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from comms.tests.test_signups_open import production  # noqa: F401
from community.tests.factories import LotFactory, make_member
from core import approval_rules, features, setup_mode
from core.models import SetupModeEvent
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.test_fresh_resume import _pass_check, _resubmit, _resume_url, _sign_in
from ledger.tests.test_capital_contribution import w as contribution_world  # noqa: F401
from ledger.tests.test_charge_reversals import w as reversal_world  # noqa: F401
from ledger.tests.test_chargebacks import w as chargeback_world  # noqa: F401
from ledger.tests.test_finance_gaps import w as plan_world  # noqa: F401
from ledger.tests.test_finextras import w as loan_world  # noqa: F401
from ledger.tests.test_journal_entries import w as journal_world  # noqa: F401
from operations.tests.test_finance_options import w as project_world  # noqa: F401
from operations.tests.test_invoices import w as invoice_world  # noqa: F401
from payments.tests.test_stripe import fake, w  # noqa: F401
from payments.tests.test_stripe_differences import d as difference_world  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
USER = r"(?:request\.)?(?:user|viewer|me)(?:\.pk)?\b"
STARTER = re.compile(
    rf"\b\w*by(?:_id)?\s*(?:!=|==)\s*{USER}|\b(?:actor|by)_id\s*(?:!=|==)\s*{USER}"
)
# Who started it, compared on a page for something other than offering the
# deciding button: file -> how many, and why each is right.
REVIEWED: dict[str, tuple[int, str]] = {
    "accounts/recovery_views.py": (1, "the proposer cancels; the refusal decides the button"),
    "accounts/suspension_views.py": (1, "the proposer of a removal, who may finish it alone"),
    "comms/inbox_ui.py": (2, "whose private note, and Withdraw instead of Decline"),
    "comms/inbox_views.py": (1, "who is answering an email now"),
    "comms/owner_comms_views.py": (1, "the one who drafted a notice withdraws it"),
    "community/merge_views.py": (1, "Withdraw instead of Decline"),
    "community/reservation_views.py": (1, "who sees what a reservation is for"),
    "core/browser_ops_views.py": (1, "who asked for a server task"),
    "core/bulk_views.py": (1, "only the one who started a bulk run follows it"),
    "core/keys_views.py": (1, "the one who asked cancels a key change"),
    "documents/board_letter_views.py": (
        3,
        "the writer agrees alone, or is told what waits on them",
    ),
    "governance/letter_views.py": (1, "or the sender when they could finish it alone"),
    "ledger/books/views.py": (3, "words for the one who asked; the templates offer the button"),
    "ledger/books/views_journal.py": (2, "the one who entered it withdraws, others refuse"),
    "ledger/capital_contribution_views.py": (1, "words beside the buttons"),
    "ledger/chargeback_views.py": (1, "the proposer withdraws"),
    "ledger/disbursement_views.py": (2, "or the proposer when they could finish it alone; words"),
    "ledger/finance_gaps_views.py": (1, "words for the one who prepared a plan"),
    "ledger/investment_views.py": (1, "beside finish_alone, which offers the button"),
    "ledger/views.py": (1, "the one who asked withdraws"),
    "ledger/views_finextras.py": (1, "the one who asked withdraws a loan"),
    "ledger/writeoff_views.py": (2, "beside proposer_alone, which offers the button"),
    "operations/finance_views.py": (
        1,
        "who entered a contract may finish it alone",
    ),
    "operations/onboarding_views.py": (1, "words beside the Approve button"),
    "operations/request_views.py": (2, "an owner's own request"),
    "templates/accounts/board/recovery.html": (2, "words; the refusal decides the button"),
    "templates/accounts/suspended_logins.html": (1, "Withdraw instead of Decline"),
    "templates/arc/_appeal.html": (1, "words: a co-owner reads that an owner of the home sent it"),
    "templates/community/my_lot.html": (1, "the one who asked withdraws"),
    "templates/community/person_detail.html": (
        2,
        "Withdraw instead of Refuse; may_decide offers the button",
    ),
    "templates/core/host_task_detail.html": (1, "words for the one who asked"),
    "templates/core/setup_mode.html": (1, "reopening setup mode always takes two people"),
    "templates/documents/records_retention.html": (1, "Withdraw instead of Decline"),
    "templates/governance/agenda/topics.html": (1, "an owner withdraws their own topic"),
    "templates/governance/consent_detail.html": (1, "the one who opened a consent withdraws it"),
    "templates/ledger/books/accounts.html": (2, "or own_ok, which offers the button"),
    "templates/ledger/books/close.html": (3, "or own_ok, which offers the button; who asked"),
    "templates/operations/capital_project_detail.html": (2, "the proposer gets no Decline"),
}


# Every approval rule and the page where its second step is decided, opened as the
# starter for D-CHECK-ASKED. A new rule: look at its page, test it, add it here.
DECIDED_ON = {
    "accounts.mfa_reset": "decisions",
    "accounts.mfa_reset_contact": "decisions",
    "accounts.recovery_shorten": "recovery_board",
    "accounts.recovery_lock": "recovery_board",
    "accounts.new_method_confirm": "mfa_new_method",
    "accounts.suspension_confirm": "suspended_logins",
    "accounts.suspension_lift": "suspended_logins",
    "accounts.login_remove": "suspended_logins",
    "community.sysadmin_grant": "decisions",
    "community.board_seat": "decisions",
    "community.person_merge": "person_merge_proposal",
    "community.delivery_request": "person_detail",
    "community.account_change": "decisions",
    "core.board_matrix": "board_permissions",
    "keys.bank_connection": "keys_change",
    "keys.stripe_change": "keys_change",
    "keys.pin_move": "keys_change",
    "keys.service_change": "keys_change",
    "server.guarded_task": "host_task_detail",
    "server.release_preview": "host_task_detail",
    "server.auto_install": "server_tasks",
    "assistant.turn_on": "decisions",
    "connector.turn_on": "decisions",
    "server.backups_fewer": "decisions",
    "records.dispose": "records_retention",
    "vendor.w9_dispose": "vendor_w9_disposal",
    "invoice.approve": "invoice_detail",
    "service.topup": "service_costs",
    "automation.turn_on": "automations",
    "automation.one_approver": "automations",
    "contract.approve": "contract_detail",
    "workorder.estimate": "work_order_detail",
    "disbursement.approve": "disbursement_detail",
    "reimbursement.approve": "reimbursement_detail",
    "capital.approve": "capital_project_detail",
    "capital.change_order": "capital_project_detail",
    "insurance.settlement": "insurance_claim_detail",
    "checks.two_signatures": "vendor_checks",
    "autopay.review": "online_payments",
    "stripe.difference_close": "online_payments",
    "payments.refund_request": "refund_request",
    "payments.autopay_resume": "online_payments",
    "vendor.activate": "vendor_onboarding_review",
    "books.reopen": "books_close",
    "books.close_note": "books_close",
    "books.basis": "books_basis",
    "books.start_history": "books_start_from_history",
    "books.close_history": "books_close_history",
    "books.opening_correction": "books_accounts",
    "books.adjustment": "journal_entry",
    "ledger.chargeback": "chargeback_detail",
    "ledger.interfund": "interfund_loan",
    "ledger.investment": "investment_detail",
    "ledger.writeoff": "writeoff_detail",
    "ledger.charge_reversal": "lot_ledger",
    "ledger.payment_plan": "payment_plan_detail",
    "ledger.opening_import": "ledger_opening_import",
    "ledger.capital_contribution": "capital_contribution_detail",
    "ledger.petty_cash_count": "petty_cash",
    "owner_comms.approve": "owner_communication",
    "owner_comms.announcement": "owner_communication",
    "owner_comms.prelaunch": "owner_communication",
    "mail_hold.signups_open": "mail_hold",
    "inbox.purge": "inbox",
    "thread.anonymity_off": "decisions",
    "inbox.address": "inbox",
    "requests.household_private": "community_settings",
    "committee.sender_name": "committee_manage",
    "agenda.reply": "agenda_item",
    "board_letter.approve": "presidents_letter",
    "board_letters.agree": "board_letter",
    "live.dispute": "meeting_live",
    "live.owner_vote": "meeting_live",
    "live.minutes_publish": "live_minutes",
    "security.lower": "security_level",
    "security.window_longer": "security_level",
    "rules.loosen": "community_settings",
    "setup_mode.reopen": "setup_mode",
    "approval_rules.loosen": "approval_rules",
}


def _pages():
    for path in ROOT.glob("*/**/*.py"):
        rel = path.relative_to(ROOT)
        if "tests" in rel.parts or rel.parts[0] == "regression":
            continue
        if "views" in path.stem or path.stem.endswith("_ui"):
            yield rel.as_posix(), path.read_text()
    for path in (ROOT / "templates").rglob("*.html"):
        yield path.relative_to(ROOT).as_posix(), path.read_text()


# --- The guards -----------------------------------------------------------------------------


def test_a_page_that_compares_the_starter_is_reviewed():
    """``started_by != user`` hides the button from the one person who may
    finish it alone in setup mode. Use ``approval_rules.decide_offered`` (or
    ``delayed.could_agree``) for the button; list any other use here."""
    found = {name: n for name, text in _pages() if (n := len(STARTER.findall(text)))}
    assert found == {name: n for name, (n, _why) in REVIEWED.items()}
    assert all(why for _n, why in REVIEWED.values())


def test_no_page_asks_whether_the_check_is_fresh_to_draw_a_button():
    """These need a check done moments ago, so a page that draws a button by
    them hides it from everyone else: they belong in the service."""
    needs_check = re.compile(
        r"approval_rules\.(?:fallback|alone|may_act_alone)\(|starter_may_finish "
    )
    assert {name for name, text in _pages() if needs_check.search(text)} == set()


def test_every_approval_rule_has_a_page_looked_at():
    from django.urls import get_resolver

    assert set(DECIDED_ON) == set(approval_rules.REGISTRY)
    names = {k for k in get_resolver().reverse_dict if isinstance(k, str)}
    assert set(DECIDED_ON.values()) <= names


# --- The pages, opened by the one who started the step ------------------------------------------


def _chargeback(get):
    from ledger import chargebacks
    from ledger.models import ChargeBack
    from ledger.tests.test_chargebacks import _propose

    world = get("chargeback_world")
    cb = _propose(world)
    url = reverse("chargeback_detail", args=[cb.pk])

    def done():
        with system_access("t"):
            return chargebacks.status(ChargeBack.objects.get(pk=cb.pk)) == "approved"

    return world.board, url, "approve", done


def _journal(get):
    from ledger.books import adjustments
    from ledger.models_adjustments import JournalEntry
    from ledger.tests.test_journal_entries import _enter

    world = get("journal_world")
    entry = _enter(world.board)
    url = reverse("journal_entry", args=[entry.pk])
    return (
        world.board,
        url,
        "approve",
        lambda: adjustments.status(JournalEntry.objects.get(pk=entry.pk)) == "approved",
    )


def _difference(get):
    from payments import differences
    from payments.tests.test_stripe_differences import _propose

    world = get("difference_world")
    _propose(world)
    return (
        world["board"],
        reverse("online_payments"),
        "Confirm and close",
        lambda: not differences.open_problems(),
    )


def _invoice(get):
    from operations.tests.test_invoices import invoice

    world = get("invoice_world")
    inv = invoice(world, 10000, by="b1")

    def done():
        inv.refresh_from_db()
        return inv.state == "approved"

    return world["b1"], reverse("invoice_detail", args=[inv.pk]), "Approve", done


def _loan(get):
    from ledger import interfund
    from ledger.models_finextras import InterfundLoan
    from ledger.tests.test_finextras import _propose

    world = get("loan_world")
    row = _propose(world, first=timezone.localdate() + datetime.timedelta(days=10))
    return (
        world["board"],
        reverse("interfund_loan", args=[row.pk]),
        "Approve",
        lambda: interfund.status(InterfundLoan.objects.get(pk=row.pk)) != "waiting",
    )


def _plan(get):
    from ledger import payment_plans
    from ledger.tests.test_finance_gaps import _arrears
    from ledger.tests.test_finance_gaps import _plan as plan

    world = get("plan_world")
    row = plan(world, _arrears(world), actor=world["board"])
    url = reverse("payment_plan_detail", args=[row.pk])
    return world["board"], url, "Approve", lambda: payment_plans.status(row) != "proposed"


def _reversal(get):
    from ledger import charge_reversals
    from ledger.models import LedgerEntry
    from ledger.tests.test_charge_reversals import _charge

    world = get("reversal_world")
    entry = _charge(world.lot_a, yesterday=True)
    charge_reversals.propose(entry, reason="Charged twice (test)", actor=world.board)

    def done():
        with system_access("t"):
            return LedgerEntry.objects.filter(reverses=entry).exists()

    return world.board, reverse("lot_ledger", args=[world.lot_a.pk]), "Approve", done


def _board():
    return make_member(board=True), make_member(board=True), make_member(board=True)


def _suspended(get):
    from accounts import suspension
    from accounts.tests.test_suspension import _req

    a, _b, c = _board()
    suspension.suspend(c, actor=a, reason="compromised", request=_req(get("rf"), a))
    return (
        a,
        reverse("suspended_logins"),
        "Confirm the suspension",
        lambda: not suspension.state_of(c).waiting_confirmation,
    )


def _removal(get):
    from accounts import suspension
    from accounts.tests.test_suspension import _req

    a, _b, _c = _board()
    owner = make_member(lots=[LotFactory()])
    suspension.propose_removal(owner, actor=a, reason="left", request=_req(get("rf"), a))
    return (
        a,
        reverse("suspended_logins"),
        "Approve the removal",
        lambda: bool(suspension.state_of(owner).removed),
    )


def _merge(get):
    from community import merges
    from community.models import Person
    from community.tests.test_person_merge import _req, _twin

    a, _b, _c = _board()
    dup, keeper = _twin(), _twin(name="Robin Keeper")
    proposal = merges.propose("merge", dup, keeper, actor=a, request=_req(get("rf"), a))

    def done():
        with system_access("t"):
            return Person.objects.get(pk=dup.pk).merged_into_id == keeper.pk

    return a, reverse("person_merge_proposal", args=[proposal.pk]), "Approve", done


def _seat(get):
    from community import services
    from community.models import BoardSeat, Person
    from community.tests.test_person_merge import _req

    a, _b, _c = _board()
    member = make_member(lots=[LotFactory()])
    with system_access("t"):
        person = Person.objects.get(user=member)
    what, _row = services.propose_board_seat(
        person=person, term_start=timezone.localdate(), actor=a, request=_req(get("rf"), a)
    )
    assert what == "proposed"

    def done():
        with system_access("t"):
            return BoardSeat.objects.filter(person=person).exists()

    return a, reverse("decisions"), "Approve", done


def _signups(get):
    from comms import signups
    from comms.models import MailHold

    get("production")
    a, _b, _c = _board()
    signups.propose_open(actor=a, request=get("fresh_post")(a))
    return a, reverse("mail_hold"), "Agree", lambda: MailHold.objects.get().signups_open


def _project(get):
    from operations import capital_projects
    from operations.tests.test_finance_options import _project as project

    world = get("project_world")
    features.set_feature("capital_projects", True, actor=SYSTEM)
    row = project(world, actor=world["board"])
    capital_projects.ask_approval(row, resolution_ref="R-1 (test)", actor=world["board"])

    def done():
        row.refresh_from_db()
        return row.state == "approved"

    return world["board"], reverse("capital_project_detail", args=[row.pk]), "Approve", done


def _change_order(get):
    from operations import capital_projects
    from operations.tests.test_finance_options import _project as project

    world = get("project_world")
    features.set_feature("capital_projects", True, actor=SYSTEM)
    row = project(world)
    capital_projects.ask_approval(row, resolution_ref="R-1 (test)", actor=world["manager"])
    capital_projects.approve(row, actor=world["board"])
    row.refresh_from_db()
    change = capital_projects.propose_change(
        row, amount_cents=20000, reason="More stone", actor=world["board"]
    )
    return (
        world["board"],
        reverse("capital_project_detail", args=[row.pk]),
        "Approve",
        lambda: capital_projects.change_order_status(change) == "approved",
    )


def _contribution(get):
    from ledger import capital_contribution
    from ledger.tests.test_capital_contribution import _contribution as contribution
    from ledger.tests.test_capital_contribution import _exempt

    world = get("contribution_world")
    _old, new, _buyer = _exempt(world)
    row = contribution(new)
    return (
        world["board"],
        reverse("capital_contribution_detail", args=[row.pk]),
        "Approve exemption",
        lambda: capital_contribution.status(row) != "awaiting",
    )


CASES = [
    _chargeback, _journal, _difference, _loan, _plan, _reversal,
    _suspended, _removal, _merge, _seat, _signups, _project, _change_order, _contribution,
]  # fmt: skip


@pytest.fixture
def fresh_post():
    from comms.tests.test_signups_open import fresh

    return fresh


@pytest.fixture
def two_people(monkeypatch):
    """Every rule at its two-person value, whoever's starting value it is."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch)


def _press(client, page, words, done):
    """Open ``page`` with an old check, press the button, pass the check."""
    html = client.get(page).content.decode()
    form = _form(html, words)
    assert form is not None, "the button is hidden because the check has lapsed"
    assert "then try again" not in html
    action, fields = form
    url = _resume_url(client.post(action or page, fields, HTTP_REFERER=f"http://testserver{page}"))
    assert not done()  # nothing happens without the check
    _pass_check(client)
    _resubmit(client, client.get(url).content.decode())
    assert done()


def _form(html: str, words: str) -> tuple[str, dict] | None:
    """The form whose button says ``words``: where it posts, and its fields."""
    for attrs, body in re.findall(r"<form([^>]*)>(.*?)</form>", html, re.S):
        for button, label in re.findall(r"<button([^>]*)>(.*?)</button>", body, re.S):
            text = " ".join(re.sub(r"<[^>]+>", " ", label).split())
            if not text.lower().startswith(words.lower()):
                continue
            fields = dict(re.findall(r'<input type="hidden" name="([^"]*)" value="([^"]*)"', body))
            fields.pop("csrfmiddlewaretoken", None)
            named = re.search(r'name="([^"]*)"[^>]*value="([^"]*)"', button)
            if named:
                fields[named[1]] = named[2]
            action = re.search(r'formaction="([^"]*)"', button) or re.search(
                r'action="([^"]*)"', attrs
            )
            return (action[1] if action else ""), fields
    return None


@pytest.mark.django_db
@pytest.mark.parametrize("case", CASES, ids=lambda c: c.__name__.strip("_"))
def test_the_starter_presses_the_button_and_is_asked_for_the_check(request, two_people, case):
    starter, page, words, done = case(request.getfixturevalue)
    client = Client()

    # Two people decide it: whoever started it gets no button, checked or not.
    _sign_in(client, starter, age=0)
    assert _form(client.get(page).content.decode(), words) is None

    setup_mode.start(reason="fresh install")
    _sign_in(client, starter, age=3600)
    _press(client, page, words, done)


@pytest.mark.django_db
def test_setup_mode_does_not_wait_for_a_notice(request):
    """The rule's own value lets the proposer finish after its notice; setup
    mode does so now. The refusal named only the notice's end, so the button
    led nowhere (stand-in review)."""
    starter, page, words, done = _removal(request.getfixturevalue)
    assert approval_rules.REGISTRY["accounts.login_remove"].notice_from_start
    client = Client()
    _sign_in(client, starter, age=0)
    assert _form(client.get(page).content.decode(), words) is None  # the notice runs
    setup_mode.start(reason="fresh install")
    _sign_in(client, starter, age=3600)
    _press(client, page, words, done)


@pytest.mark.django_db
def test_after_the_rules_waiting_days_the_check_is_asked(request, two_people):
    """ "The starter may finish it after N days": the same (stand-in review)."""
    from operations import services
    from operations.models import Invoice
    from operations.tests.test_invoices import invoice

    # Not the vendor's first bill, which the days never finish (D-SIMPLER).
    world = request.getfixturevalue("invoice_world")
    services.approve(invoice(world, 5000, by="b2", number="0999"), actor=world["b1"])
    starter, page, words, done = _invoice(request.getfixturevalue)
    approval_rules._record("invoice.approve", approval_rules.ESCALATE, 3, actor=None, how="test")
    client = Client()
    _sign_in(client, starter, age=3600)
    assert _form(client.get(page).content.decode(), words) is None  # too early
    Invoice.objects.update(created_at=timezone.now() - datetime.timedelta(days=4))
    _press(client, page, words, done)


@pytest.mark.django_db
def test_a_disposals_notice_still_hides_confirm_from_its_proposer():
    """Nothing to confirm while its own notice runs: the service refuses the
    proposer, check or not (outside setup mode)."""
    text = (ROOT / "templates/documents/records_retention.html").read_text()
    assert "{% if req.notice %}{% could_agree req.notice.action as confirm_ok %}" in text


@pytest.mark.django_db
@pytest.mark.parametrize("case", CASES, ids=lambda c: c.__name__.strip("_"))
def test_the_service_refuses_the_starter_outside_setup_mode(request, two_people, case):
    """The button is only a way in: posting the same step without setup mode
    changes nothing, even right after a check."""
    starter, page, words, done = case(request.getfixturevalue)
    client = Client()
    setup_mode.start(reason="fresh install")
    _sign_in(client, starter, age=0)
    action, fields = _form(client.get(page).content.decode(), words)
    SetupModeEvent.objects.create(kind=SetupModeEvent.Kind.ENDED_EARLY, reason="test")
    client.post(action or page, fields, HTTP_REFERER=f"http://testserver{page}")
    assert not done()


@pytest.mark.django_db
def test_setup_mode_never_reaches_a_charge_back_on_ones_own_home(request, two_people):
    """Whoever proposed it may finish it alone, unless the home became theirs."""
    from community import services
    from community.models import Person

    starter, page, words, done = _chargeback(request.getfixturevalue)
    home = request.getfixturevalue("chargeback_world").lot_a
    with system_access("t"):
        person = Person.objects.get(user=starter)
    services.record_ownership(
        person=person, lot=home, start_date=timezone.localdate(), actor=SYSTEM
    )
    setup_mode.start(reason="fresh install")
    client = Client()
    _sign_in(client, starter, age=0)
    assert _form(client.get(page).content.decode(), words) is None
    client.post(page, {"action": "approve"}, HTTP_REFERER=f"http://testserver{page}")
    assert not done()


@pytest.mark.django_db
@pytest.mark.parametrize("case", [_chargeback, _journal, _difference], ids=["cb", "je", "sd"])
def test_a_rule_set_to_one_person_still_asks_for_the_check(request, two_people, case):
    """The rule's own "fresh check" is off here: finishing one's own step alone asks
    for it all the same."""
    key = {_chargeback: "ledger.chargeback", _journal: "books.adjustment"}.get(
        case, "stripe.difference_close"
    )
    starter, page, words, done = case(request.getfixturevalue)
    approval_rules._record(key, approval_rules.APPROVERS, "one", actor=None, how="test")
    assert not approval_rules.fresh_on(key)
    client = Client()
    _sign_in(client, starter, age=3600)
    _press(client, page, words, done)


@pytest.mark.django_db
def test_who_entered_an_invoice_is_never_offered_a_refused_reject(request, two_people):
    starter, page, _words, _done = _invoice(request.getfixturevalue)
    world = request.getfixturevalue("invoice_world")
    setup_mode.start(reason="fresh install")
    client = Client()
    _sign_in(client, starter, age=0)
    assert _form(client.get(page).content.decode(), "Reject") is None
    _sign_in(client, world["b2"], age=0)
    assert _form(client.get(page).content.decode(), "Reject") is not None
