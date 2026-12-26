"""Pay codes on statements (D-PAY-CODE, owner 2026-12-19): pay a home's
amount due without signing in, nudged toward an account. A fake stands in for
api.stripe.com: nothing here reaches the network."""

from __future__ import annotations

import datetime
import re

import pytest
from django.core import mail
from django.db import IntegrityError, transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.services import record_ownership
from community.tests.factories import PersonFactory, days_ago, make_member
from core.models import FeatureSetting
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import services as ledger
from payments import pay_codes
from payments.models import PendingCheckout, StatementPayCode, StripePayment
from payments.tests.test_stripe import fake, w  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.fixture
def on(w, monkeypatch):  # noqa: F811
    FeatureSetting.objects.create(key=pay_codes.FEATURE, enabled=True)
    # The shared world's owner has a login; the tests of what a code does are
    # about homes without one (test_a_code_stops_once_an_owner_signs_up).
    monkeypatch.setattr(pay_codes, "_signed_up_since", lambda row: False)
    return w


def _no_login(w):  # noqa: F811
    """The home's owner has no working login (owner 2026-12-20: only such homes'
    statements carry a pay code)."""
    from django.contrib.auth import get_user_model

    get_user_model().objects.filter(pk=w["owner"].pk).update(is_active=False)


def _code(w):  # noqa: F811
    return pay_codes.issue(w["lot"])


def _open(client, raw):
    return client.get(reverse("pay_code_open", args=[raw]))


def _checkouts():
    with system_access("t"):
        return list(PendingCheckout.objects.order_by("id"))


# --- Off by default ----------------------------------------------------------------------


@pytest.mark.parametrize("name", ["pay_code", "pay_guest", "pay_guest_account"])
def test_every_page_is_404_while_the_feature_is_off(client, w, name):  # noqa: F811
    assert client.get(reverse(name)).status_code == 404


def test_the_sign_in_page_offers_it_only_while_on(client, w):  # noqa: F811
    assert (
        'data-testid="just-want-to-pay"'
        not in client.get(reverse("account_login")).content.decode()
    )
    FeatureSetting.objects.create(key=pay_codes.FEATURE, enabled=True)
    page = client.get(reverse("account_login")).content.decode()
    assert 'data-testid="just-want-to-pay"' in page and reverse("pay_code") in page
    # Owner 2026-12-20: only a small link at the foot of the page, after "Can't sign in?".
    assert "Have a statement code? Pay here" in page
    assert page.index(reverse("signin_help")) < page.index('data-testid="just-want-to-pay"')
    assert "Just want to pay?" not in page


# --- The code ------------------------------------------------------------------------------


def test_the_code_is_unguessable_and_only_its_hash_is_kept(on):
    raw = _code(on)
    assert len(raw) == 16
    with system_access("t"):
        row = StatementPayCode.objects.get()
    assert raw not in row.token_hash and len(row.token_hash) == 64
    assert row.expires_at > timezone.now() + datetime.timedelta(days=59)
    event = AuditEvent.objects.get(action="pay_code.issued")
    assert raw not in str(event.metadata)
    assert pay_codes.find(raw.lower()) == row  # case, spaces and dashes don't matter
    assert pay_codes.find("-".join(raw[i : i + 4] for i in range(0, 16, 4))) == row


def test_every_statement_gets_a_new_code_and_older_ones_keep_working(on):
    first, second = _code(on), _code(on)
    assert first != second
    assert pay_codes.find(first) is not None and pay_codes.find(second) is not None


def test_an_expired_or_revoked_code_does_not_work(on):
    raw = _code(on)
    with system_access("t"):
        StatementPayCode.objects.update(expires_at=timezone.now() - datetime.timedelta(seconds=1))
    assert pay_codes.find(raw) is None
    raw = _code(on)
    with system_access("t"):
        StatementPayCode.objects.filter(revoked_at__isnull=True).update(revoked_at=timezone.now())
    assert pay_codes.find(raw) is None


def test_a_sale_ends_the_code(on):
    from community.models import Account

    raw = _code(on)
    with system_access("t"):
        Account.objects.filter(lot=on["lot"]).update(closed_on=timezone.localdate())
        Account.objects.create(lot=on["lot"], number="NEW-1", opened_on=timezone.localdate())
    assert pay_codes.find(raw) is None


def test_a_wrong_code_gets_one_neutral_answer_and_is_rate_limited(client, on):
    for _ in range(3):
        page = client.post(reverse("pay_code"), {"code": "ABCD-EFGH-JKLM-NPQR"})
        assert "That code doesn" in page.content.decode()
    assert AuditEvent.objects.filter(action="invite.code_refused").count() == 3
    from django.core.cache import cache

    statuses = {client.post(reverse("pay_code"), {"code": "X"}).status_code for _ in range(40)}
    assert 429 in statuses
    cache.clear()


def test_the_qr_code_leaves_the_address_bar_at_once(client, on):
    raw = _code(on)
    response = _open(client, raw)
    assert response.status_code == 302 and response["Location"] == reverse("pay_guest")
    page = client.get(reverse("pay_guest")).content.decode()
    assert raw not in page


# --- What the page shows -------------------------------------------------------------------


def test_the_page_shows_only_the_street_address_and_the_amount_due(client, on):
    _open(client, _code(on))
    page = client.get(reverse("pay_guest")).content.decode()
    assert "1 Alpha Way" in page and "$150.00" in page
    owner = on["owner"]
    with system_access("t"):
        person = owner.person
    assert person.display_name not in page
    assert "Pond fee" not in page and "Gate key" not in page  # no activity
    assert "2 Bravo Way" not in page and "$70.00" not in page  # no other home
    assert "Stripe" not in page  # the supplier is never named
    assert page.count('name="method"') == 3
    assert 'name="amount"' not in page  # no typed amount


def test_the_pay_code_pages_show_the_sign_in_background(client, on):
    """Owner 2026-12-19: the pay-code pages use the same background settings as
    sign-in and the owner setup steps (desktop and phone pictures)."""
    from community import branding
    from community.tests.factories import make_member
    from community.tests.test_branding import _jpeg_with_gps

    board = make_member(board=True)
    desktop = branding.set_login_background(_jpeg_with_gps((1920, 1080)), actor=board)
    phone = branding.set_login_background(
        _jpeg_with_gps((1080, 1920)), variant="phone", actor=board
    )
    desktop_url = reverse("login_background_image", args=[desktop.pk])
    phone_url = reverse("login_background_image", args=[phone.pk])
    _owner_without_login(on["lot"], "casey.morgan@example.com")
    pages = [client.get(reverse("pay_code"))]
    _open(client, _code(on))
    pages += [client.get(reverse("pay_guest")), client.get(reverse("pay_guest_account"))]
    for response in pages:
        page = response.content.decode()
        assert response.status_code == 200, response.request["PATH_INFO"]
        assert '<main id="main" class="auth has-bg">' in page, response.request["PATH_INFO"]
        assert f'media="(max-width: 700px)" srcset="{phone_url}' in page
        assert f'<img src="{desktop_url}"' in page


def test_without_the_code_the_pay_page_sends_you_to_type_one(client, on):
    assert client.get(reverse("pay_guest"))["Location"] == reverse("pay_code")


def test_the_session_marker_runs_out(client, on, monkeypatch):
    _open(client, _code(on))
    import time

    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + pay_codes.SESSION_SECONDS + 1)
    assert client.get(reverse("pay_guest"))["Location"] == reverse("pay_code")


# --- Paying ----------------------------------------------------------------------------------


def test_paying_records_the_payment_with_no_person_and_emails_the_owners(
    client, on, django_capture_on_commit_callbacks
):
    _open(client, _code(on))
    response = client.post(reverse("pay_guest"), {"method": "debit"})
    assert response.status_code == 200
    assert 'href="https://checkout.stripe.com/' in response.content.decode()
    (checkout,) = _checkouts()
    assert checkout.user_id is None and checkout.person_id is None and checkout.pay_code_id
    assert checkout.base_cents == 15_000 and checkout.surcharge_cents == 0
    assert sorted(checkout.charge_ids) == sorted([on["c1"].pk, on["c2"].pk])
    on["fake"].pay(checkout.session_id, funding="debit")
    mail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        page = client.get(
            reverse("pay_guest_return", args=[checkout.pk]), {"session_id": checkout.session_id}
        ).content.decode()
    assert 'data-testid="guest-paid"' in page
    with system_access("t"):
        assert StripePayment.objects.filter(checkout=checkout).exists()
    assert ledger.balance(on["lot"].pk) == 0
    event = AuditEvent.objects.get(action="payments.checkout_started")
    assert event.actor_id is None and event.metadata["pay_code"] is True


def test_the_credit_surcharge_applies_as_usual(client, on):
    _open(client, _code(on))
    client.post(reverse("pay_guest"), {"method": "credit"})
    (checkout,) = _checkouts()
    assert checkout.surcharge_cents == 450  # 3% of $150.00


def test_nothing_due_offers_nothing_to_pay(client, on):
    ledger.record_payment(
        lot=on["lot"],
        amount_cents=15_000,
        received_on=timezone.localdate(),
        reference="9",
        actor=on["board"],
    )
    _open(client, _code(on))
    page = client.get(reverse("pay_guest")).content.decode()
    assert 'data-testid="guest-nothing-due"' in page and 'name="method"' not in page
    client.post(reverse("pay_guest"), {"method": "bank"})
    assert _checkouts() == []


def test_a_code_starts_at_most_five_payments_an_hour(client, on):
    _open(client, _code(on))
    for _ in range(5):
        client.post(reverse("pay_guest"), {"method": "bank"})
    client.post(reverse("pay_guest"), {"method": "bank"})
    assert len(_checkouts()) == 5


def test_a_return_page_opens_only_with_its_own_code(client, on, fake):  # noqa: F811
    _open(client, _code(on))
    client.post(reverse("pay_guest"), {"method": "bank"})
    (checkout,) = _checkouts()
    from django.test import Client

    stranger = Client()
    assert stranger.get(reverse("pay_guest_return", args=[checkout.pk])).status_code == 404
    other = Client()
    _open(other, _code(on))
    assert other.get(reverse("pay_guest_return", args=[checkout.pk])).status_code == 404


def test_a_signed_in_checkout_can_never_also_carry_a_pay_code(on):
    raw = _code(on)
    row = pay_codes.find(raw)
    with system_access("t"), pytest.raises(IntegrityError), transaction.atomic():
        PendingCheckout.objects.create(
            nonce="n" * 64,
            lot=on["lot"],
            person=None,
            user=None,
            pay_code=None,
            method="bank",
            base_cents=100,
            total_cents=100,
            expires_at=timezone.now(),
        )
    with system_access("t"), pytest.raises(IntegrityError), transaction.atomic():
        PendingCheckout.objects.create(
            nonce="m" * 64,
            lot=on["lot"],
            pay_code=row,
            save_bank=True,
            method="bank",
            base_cents=100,
            total_cents=100,
            expires_at=timezone.now(),
        )


# --- The statement ---------------------------------------------------------------------------


def test_a_mailed_statement_carries_a_new_pay_code_and_the_emailed_one_does_not(on):
    from ledger import letters

    _no_login(on)
    paras, _ = letters.statement_paragraphs(on["lot"], mailed=True, pay_code=True)
    text = str(paras)
    assert "no sign-in needed" in text
    with system_access("t"):
        assert StatementPayCode.objects.filter(lot=on["lot"]).count() == 1
    paras, _ = letters.statement_paragraphs(on["lot"], mailed=False)
    # D-ONE-QR: the emailed copy points to the pay page, with no code of its own.
    assert "Type the pay code from your latest statement" in str(paras)
    with system_access("t"):
        assert StatementPayCode.objects.count() == 1


def test_no_pay_code_on_statements_while_off(w):  # noqa: F811
    from ledger import letters

    paras, _ = letters.statement_paragraphs(w["lot"], mailed=True, pay_code=True)
    assert "no sign-in needed" not in str(paras)
    with system_access("t"):
        assert not StatementPayCode.objects.exists()


# --- Activate my account -----------------------------------------------------------------------


def _owner_without_login(lot, email=""):
    person = PersonFactory(email=email)
    record_ownership(lot=lot, person=person, start_date=days_ago(1), actor=SYSTEM)
    return person


def test_automatic_payments_are_offered_only_while_they_are_on(client, on):
    """#540 SIR-505: the page before the account says the same as the email."""
    _owner_without_login(on["lot"], "casey.morgan@example.com")
    _open(client, _code(on))
    for state in (False, True):
        FeatureSetting.objects.update_or_create(key="autopay", defaults={"enabled": state})
        page = client.get(reverse("pay_guest")).content.decode()
        assert "see your statements and" in page.replace("See your", "see your")
        assert ("Set up automatic payments" in page) is state
        end = render_to_string(
            "payments/guest/return.html",
            {"can_sign_up": True, "has_code": True, "autopay_offered": state},
        )
        assert ("set up automatic payments" in end) is state


def test_make_my_account_lists_only_this_homes_owners_without_a_login(client, on):
    casey = _owner_without_login(on["lot"], "casey.morgan@example.com")
    elsewhere = _owner_without_login(on["other_lot"], "far.away@example.com")
    _open(client, _code(on))
    page = client.get(reverse("pay_guest")).content.decode()
    assert 'data-testid="guest-make-account"' in page
    page = client.get(reverse("pay_guest_account")).content.decode()
    # First name and last initial only (catch-up #329, BUG-004).
    assert pay_codes.short_name(casey.display_name) in page
    if len(casey.display_name.split()) > 1:
        assert casey.display_name not in page
    assert f'value="{casey.pk}"' in page
    assert f'value="{elsewhere.pk}"' not in page
    with system_access("t"):
        assert f'value="{on["owner"].person.pk}"' not in page  # already has a login
    response = client.post(reverse("pay_guest_account"), {"owner": str(elsewhere.pk)})
    assert "Pick your name" in response.content.decode()


def test_an_owner_with_an_email_on_file_gets_the_usual_invitation(
    client, on, django_capture_on_commit_callbacks
):
    casey = _owner_without_login(on["lot"], "casey.morgan@example.com")
    _open(client, _code(on))
    from unittest import mock

    with mock.patch("accounts.tasks.send_invitation.defer"):
        page = client.post(reverse("pay_guest_account"), {"owner": str(casey.pk)}).content.decode()
    assert 'data-testid="guest-account-emailed"' in page
    assert "casey.morgan@example.com" not in page and "c" in page  # masked
    assert AuditEvent.objects.filter(action="pay_code.signup_started").count() == 1
    assert client.get(reverse("pay_guest"))["Location"] == reverse("pay_code")  # code forgotten


def test_an_owner_with_no_email_is_never_signed_up_from_a_code(client, on):
    """Release 0.146 review SIR-001/EXP-001: whoever holds a statement (the
    board and the manager print them) never chooses an owner's address: an
    owner with no email on file isn't listed and is told to ask the board."""
    FeatureSetting.objects.create(key="paper_invitations", enabled=True)
    casey = _owner_without_login(on["lot"])
    _open(client, _code(on))
    assert casey.display_name not in client.get(reverse("pay_guest_account")).content.decode()
    response = client.post(reverse("pay_guest_account"), {"owner": str(casey.pk)})
    assert response.status_code == 200
    assert "Pick your name" in response.content.decode()
    from accounts import home_signup

    with pytest.raises(home_signup.HomeSignupError, match="Ask the board for an invitation"):
        home_signup.start_from_pay_code(on["lot"].pk, casey.pk, [casey.pk])
    assert not AuditEvent.objects.filter(action="pay_code.signup_started").exists()
    with system_access("t"):
        from accounts.models import Invitation

        assert not Invitation.objects.filter(person=casey).exists()


def test_no_email_never_lets_the_code_holder_pick_an_address_for_a_role_or_another_home(client, on):
    """Release 0.142 review EXP-001 carried to pay codes: whoever holds the
    statement would choose the address, so an owner with no email on file,
    with a role or another home or not, is never signed up that way."""
    from accounts.tests.test_home_signup import _arc_role

    FeatureSetting.objects.create(key="paper_invitations", enabled=True)
    reviewer = _owner_without_login(on["lot"])
    _arc_role(reviewer)
    two_homes = _owner_without_login(on["lot"])
    record_ownership(lot=on["other_lot"], person=two_homes, start_date=days_ago(1), actor=SYSTEM)
    for person in (reviewer, two_homes):
        c = client.__class__()
        _open(c, _code(on))
        response = c.post(reverse("pay_guest_account"), {"owner": str(person.pk)})
        assert response.status_code == 200
        assert "Pick your name" in response.content.decode()
    assert not AuditEvent.objects.filter(action="pay_code.signup_started").exists()


def test_no_email_and_no_letters_asks_the_board(on):
    from accounts import home_signup

    casey = _owner_without_login(on["lot"])
    with pytest.raises(home_signup.HomeSignupError, match="Ask the board for an invitation"):
        home_signup.start_from_pay_code(on["lot"].pk, casey.pk, [casey.pk])


def test_five_sign_ups_a_day_per_home(client, on):
    from unittest import mock

    people = [_owner_without_login(on["lot"], f"owner{n}@example.com") for n in range(6)]
    from django.test import Client

    last = ""
    with mock.patch("accounts.tasks.send_invitation.defer"):
        for person in people:
            c = Client()
            _open(c, _code(on))
            last = c.post(reverse("pay_guest_account"), {"owner": str(person.pk)})
    assert "started several times" in last.content.decode()
    assert AuditEvent.objects.filter(action="pay_code.signup_started").count() == 5


def test_codes_never_reach_the_audit_log(client, on):
    raw = _code(on)
    _open(client, raw)
    client.post(reverse("pay_guest"), {"method": "bank"})
    for event in AuditEvent.objects.all():
        assert raw not in str(event.metadata)
    assert not re.search(raw, str(list(AuditEvent.objects.values_list("metadata", flat=True))))


# --- Release 0.146 review (SIR-001, SIR-002, SIR-004, SIR-501, SIR-502, SIR-505) -----------


def test_a_download_preview_or_reprint_never_makes_a_live_code(on):
    """SIR-001/SIR-505: only a statement going into a mailing carries a code;
    a board, manager or auditor download is a plain statement."""
    from ledger import letters

    paras, _ = letters.statement_paragraphs(on["lot"], mailed=True)
    assert "no sign-in needed" not in str(paras)
    letters.statement_pdf(on["lot"], mailed=True)
    with system_access("t"):
        assert not StatementPayCode.objects.exists()


def test_a_former_owners_statement_never_pays_the_buyers_account(on):
    """SIR-501: a statement printed for an account that is no longer the
    home's open account carries no code."""
    from community.models import Account
    from ledger import letters

    with system_access("t"):
        old = Account.objects.get(lot=on["lot"], closed_on__isnull=True)
        Account.objects.filter(pk=old.pk).update(closed_on=timezone.localdate())
        Account.objects.create(lot=on["lot"], number="NEW-2", opened_on=timezone.localdate())
    paras, _ = letters.statement_paragraphs(on["lot"], mailed=True, pay_code=True, account=old.pk)
    assert "no sign-in needed" not in str(paras)
    assert pay_codes.issue(on["lot"], account=old.pk) == ""
    with system_access("t"):
        assert not StatementPayCode.objects.exists()


def test_a_code_without_an_account_pays_nothing(on):
    """SIR-004: a code made while the home had no open account never works."""
    raw = _code(on)
    with system_access("t"):
        StatementPayCode.objects.update(account=None)
    assert pay_codes.find(raw) is None


def test_a_bank_payment_on_its_way_is_not_asked_for_again(on):
    """SIR-502: one-time bank payments still processing come off the amount."""
    from payments.models import CheckoutState

    raw = _code(on)
    row = pay_codes.find(raw)
    assert pay_codes.amount_due(row)[0] == 15_000
    with system_access("t"):
        PendingCheckout.objects.create(
            nonce="n" * 64,
            lot=on["lot"],
            account=row.account,
            pay_code=row,
            method="bank",
            charge_ids=[],
            base_cents=15_000,
            total_cents=15_000,
            state=CheckoutState.PROCESSING,
            expires_at=timezone.now() + datetime.timedelta(hours=1),
        )
    assert pay_codes.amount_due(row) == (0, [])


def test_the_code_holder_never_cancels_a_pending_invitation(client, on):
    """SIR-002: a new invitation would cancel the owner's pending one; the
    pay code's sign-up leaves it alone and says one is waiting."""
    from unittest import mock

    from accounts.models import Invitation
    from accounts.services import create_invitation

    casey = _owner_without_login(on["lot"], "casey.morgan@example.com")
    with mock.patch("accounts.tasks.send_invitation.defer"):
        create_invitation(person=casey, actor=on["board"])
    with system_access("t"):
        before = set(Invitation.objects.pending().values_list("pk", flat=True))
    _open(client, _code(on))
    page = client.post(reverse("pay_guest_account"), {"owner": str(casey.pk)}).content.decode()
    assert "already waiting for you" in page
    assert not AuditEvent.objects.filter(action="pay_code.signup_started").exists()
    with system_access("t"):
        assert set(Invitation.objects.pending().values_list("pk", flat=True)) == before


def test_an_autopay_debit_on_its_way_is_not_asked_for_again(on, monkeypatch):
    """SIR-502 (round 2): automatic bank debits still processing count too."""
    from payments import bank_status

    row = pay_codes.find(_code(on))
    monkeypatch.setattr(bank_status, "all_processing_cents", lambda lot_id: 15_000)
    assert pay_codes.amount_due(row) == (0, [])


def test_downloading_a_statement_mailing_again_makes_no_live_code(on, monkeypatch):
    """Round 2 (SIR-001/EXP-001/BUG-001): a statement batch's print carries
    codes only while it is to be mailed by hand (``_printing_for_mail``); the
    preview and a print once the mailing is closed or handed to the
    print-and-mail service (whose own copy is made by ``statement_part``)
    carry none."""
    from comms import paper_statements, papermail

    calls = []

    def fake_paras(lot, **kw):
        calls.append(kw.get("pay_code"))
        return [], 0

    monkeypatch.setattr("ledger.services.paper_statement_paragraphs", fake_paras)
    monkeypatch.setattr(
        papermail,
        "_letters",
        lambda m: [{"lot": on["lot"], "owner_names": "A", "address": "1", "index": 0}],
        raising=False,
    )
    monkeypatch.setattr(
        "comms.papermail._letters",
        lambda m: [{"lot": on["lot"], "owner_names": "A", "address": "1", "index": 0}],
    )
    monkeypatch.setattr(paper_statements, "letter_account", lambda m, x: None)
    monkeypatch.setattr(paper_statements, "_opening_on", lambda m: None)
    monkeypatch.setattr("comms.paper_fee.letter_words", lambda m, x: ())

    class M:
        pk = 1
        subject = "S"
        letter_date = timezone.localdate()

    for open_by_hand, first_only, want in (
        (True, False, True),
        (True, True, False),
        (False, False, False),
    ):
        calls.clear()
        monkeypatch.setattr(papermail, "_printing_for_mail", lambda m, only, o=open_by_hand: o)
        paper_statements.batch_pdf(M(), duplex=False, first_only=first_only)
        assert calls == [want]


# --- Release 0.146 CodeRabbit ---------------------------------------------------------------


def test_the_online_payments_switch_turns_pay_codes_off_too(client, on):
    FeatureSetting.objects.update_or_create(key="online_payments", defaults={"enabled": False})
    assert not pay_codes.enabled()
    assert client.get(reverse("pay_code")).status_code == 404


def test_a_receipt_after_a_sale_never_reaches_the_buyers(client, on, monkeypatch):
    from types import SimpleNamespace

    from payments import receipts

    sent = []
    monkeypatch.setattr("comms.notify.send_now", lambda to, **kw: sent.append(to))
    monkeypatch.setattr("ledger.notice_email.recipients", lambda lot_id: ["buyer@example.com"])
    monkeypatch.setattr("ledger.accounts.current_account_id", lambda lot_id: 999_999)
    payment = SimpleNamespace(
        checkout=SimpleNamespace(user=None, account_id=1), lot_id=on["lot"].pk, lot=on["lot"]
    )
    receipts.email_receipt(payment)
    assert sent == []


# --- Owner 2026-12-20: only homes without a login; the wording -----------------------------


def test_a_home_where_an_owner_has_a_login_gets_no_pay_code(on):
    from ledger import letters

    assert pay_codes.home_has_login(on["lot"].pk)
    paras, _ = letters.statement_paragraphs(on["lot"], mailed=True, pay_code=True)
    text = str(paras)
    assert "no sign-in needed" not in text
    assert "Pay online: the quickest way to pay" in text
    with system_access("t"):
        assert not StatementPayCode.objects.exists()


def test_an_inactive_login_counts_as_no_login(on):
    from ledger import letters

    _no_login(on)
    assert not pay_codes.home_has_login(on["lot"].pk)
    assert pay_codes.home_has_login(on["other_lot"].pk)  # another home's login is its own
    paras, _ = letters.statement_paragraphs(on["lot"], mailed=True, pay_code=True)
    assert "no sign-in needed" in str(paras)


def test_a_login_with_no_way_in_yet_counts_as_no_login(on):
    """Release 0.149 review SIR-501: an accepted invitation with no passkey, app
    or working phone codes can't sign in, so the statement keeps the code."""
    from allauth.mfa.models import Authenticator

    Authenticator.objects.filter(user=on["owner"]).delete()
    assert not pay_codes.home_has_login(on["lot"].pk)
    assert pay_codes.home_has_login(on["other_lot"].pk)


def test_a_former_owners_login_does_not_count(on):
    """A sold home: the seller's ownership ended, so the seller's login is not the home's."""
    from community.models import Ownership

    with system_access("t"):
        Ownership.objects.filter(lot=on["lot"]).update(end_date=days_ago(1))
    assert not pay_codes.home_has_login(on["lot"].pk)


def test_the_wording_never_says_the_code_pays(client, on):
    from ledger import letters

    _no_login(on)
    page = client.get(reverse("pay_code")).content.decode()
    assert "Type the pay code from your latest statement." in page
    assert "code pays" not in page and "only lets you pay" not in page  # shorter (2026-12-20)
    paras, _ = letters.statement_paragraphs(on["lot"], mailed=True, pay_code=True)
    # Owner 2026-12-20: fewer words; the statement only says to keep it private.
    assert "Keep your pay code private" in str(paras) and "code pays" not in str(paras)


# --- Emailed statements of a home with no sign-in (catch-up #419 BUG-003) -------------------


def _email_send(on, monkeypatch, *, has_login=False, second_may_pay=True):
    """Send this month's statement email to two of the home's people (both
    stand-ins for the owners on record) and return the messages."""
    from community.models import Account
    from ledger import statement_email

    monkeypatch.setattr(
        statement_email,
        "recipients",
        lambda account, on=None: [
            statement_email.Recipient("a@example.test", True, has_login),
            statement_email.Recipient("b@example.test", second_may_pay, has_login),
        ],
    )
    with system_access("t"):
        account = Account.objects.get(lot=on["lot"], closed_on__isnull=True)
    today = timezone.localdate()
    statement_email.send_for_account(account, year=today.year, month=today.month)
    return mail.outbox


def test_an_emailed_statement_of_a_home_with_no_sign_in_carries_one_working_code(
    client, on, monkeypatch
):
    """BUG-003: the email carries a /pay link holding a new code (one per
    send, not per address) and the code to type; the link opens the pay page."""
    _no_login(on)
    sent = _email_send(on, monkeypatch)
    assert len(sent) == 2
    with system_access("t"):
        assert StatementPayCode.objects.filter(lot=on["lot"]).count() == 1
    body = sent[0].body
    assert "Pay online, no sign-in needed:" in body
    link = re.search(r"https?://\S+/pay/code/(\S+?)/?$", body, re.M)
    assert link, body
    assert sent[1].body == body  # the same code for every address of the send
    raw = link.group(1)
    response = _open(client, raw)
    assert response.status_code in (200, 302)
    assert "Keep this email private" in body
    # The code itself never reaches the audit log.
    assert raw not in str(list(AuditEvent.objects.values_list("metadata", flat=True)))


def test_an_emailed_statement_of_a_home_with_a_sign_in_carries_no_code(on, monkeypatch):
    sent = _email_send(on, monkeypatch, has_login=True)
    assert sent and "no sign-in needed" not in sent[0].body
    with system_access("t"):
        assert not StatementPayCode.objects.exists()


def _live(on):
    from ledger.accounts import current_account_id

    with system_access("t"):
        return pay_codes._live(current_account_id(on["lot"].pk)).count()


def _contact(on, **dates):
    from community.models import AccountContact
    from ledger.accounts import current_account_id

    with system_access("t"):
        return AccountContact.objects.create(
            account_id=current_account_id(on["lot"].pk),
            person=make_member().person,
            kind="authorized",
            **{"start_date": days_ago(40), **dates},
        )


def test_a_contact_who_leaves_ends_the_codes_they_may_have_seen(on):
    """#457 EXP-001: their email still held a working link."""
    contact = _contact(on)
    _no_login(on)
    raw = pay_codes.issue(on["lot"])
    assert pay_codes.find(raw) is not None
    community.end_account_contact(contact, actor=on["board"])
    assert pay_codes.find(raw) is None and _live(on) == 0
    event = AuditEvent.objects.get(action="pay_code.revoked")
    assert event.metadata["reason"] == "contact_ended" and event.metadata["count"] == 1
    # A code made after they left works.
    assert pay_codes.find(pay_codes.issue(on["lot"])) is not None


def test_a_co_owner_who_leaves_ends_the_codes(on):
    from community.models import Ownership

    with system_access("t"):
        co_owner = community.record_ownership(
            person=make_member().person, lot=on["lot"], start_date=days_ago(30), actor=SYSTEM
        )
    _no_login(on)
    raw = pay_codes.issue(on["lot"])
    community.end_ownership(co_owner, actor=on["board"])
    assert pay_codes.find(raw) is None and _live(on) == 0
    with system_access("t"):
        assert Ownership.objects.active().filter(lot=on["lot"]).exists()


def test_codes_stay_when_nobody_really_left(on):
    """SIR-2001/SIR-2502: a spouse added by re-recording the household, a
    contact not on the account yet, and a duplicate record merged away."""
    from community.models import Person

    _no_login(on)
    raw = pay_codes.issue(on["lot"])
    with system_access("t"):  # made some days ago
        StatementPayCode.objects.update(created_at=timezone.now() - datetime.timedelta(days=9))
        owner = Person.objects.get(user=on["owner"])
    community.transfer_lot(
        on["lot"],
        new_owners=[owner, make_member().person],
        transfer_date=timezone.localdate(),
        actor=SYSTEM,
    )
    assert pay_codes.find(raw) is not None
    later = _contact(on, start_date=timezone.localdate() + datetime.timedelta(days=3))
    community.end_account_contact(later, actor=on["board"])
    assert pay_codes.find(raw) is not None
    dup = _contact(on, end_date=timezone.localdate())
    assert pay_codes.find(raw) is None
    with system_access("t"):  # merged into someone who isn't on the account: still left
        stranger = make_member().person
        Person.objects.filter(pk=dup.person_id).update(merged_into=stranger)
    assert pay_codes.find(raw) is None  # SIR-2051
    with system_access("t"):
        Person.objects.filter(pk=dup.person_id).update(merged_into=owner)
    assert pay_codes.find(raw) is not None and pay_codes.working_count(on["board"], on["lot"]) == 1


def test_a_leaving_planned_ahead_ends_the_codes_on_its_day(on):
    contact = _contact(on, end_date=timezone.localdate() + datetime.timedelta(days=5))
    _no_login(on)
    raw = pay_codes.issue(on["lot"])
    assert pay_codes.find(raw) is not None
    with system_access("t"):  # their last day has come; the code is older
        StatementPayCode.objects.update(created_at=timezone.now() - datetime.timedelta(days=9))
        type(contact).objects.filter(pk=contact.pk).update(end_date=timezone.localdate())
    assert pay_codes.find(raw) is None


def test_a_code_stays_ended_when_the_person_comes_back(on):
    """#474: they left on a planned day and joined the same account again later."""
    from community.models import AccountContact

    today = timezone.localdate()
    contact = _contact(on)
    _no_login(on)
    raw = pay_codes.issue(on["lot"])
    with system_access("t"):
        StatementPayCode.objects.update(created_at=timezone.now() - datetime.timedelta(days=9))
        AccountContact.objects.filter(pk=contact.pk).update(end_date=days_ago(4))
    assert pay_codes.find(raw) is None
    again = {"person": contact.person, "account": contact.account, "kind": contact.kind}
    with system_access("t"):
        back = AccountContact.objects.create(**again, start_date=today)
    assert pay_codes.find(raw) is None
    with system_access("t"):  # recorded again from the day they left: they never did
        AccountContact.objects.filter(pk=back.pk).update(start_date=days_ago(4))
    assert pay_codes.find(raw) is not None
    with system_access("t"):  # and once more, the household recorded a second time
        AccountContact.objects.filter(pk=back.pk).update(end_date=days_ago(2))
        AccountContact.objects.create(**again, start_date=days_ago(2))
    assert pay_codes.find(raw) is not None


def test_the_board_cancels_a_homes_codes(client, on):
    _no_login(on)
    raw = pay_codes.issue(on["lot"])
    client.force_login(on["board"])
    url = reverse("lot_ledger", args=[on["lot"].pk])
    cancel = reverse("lot_ledger_action", args=[on["lot"].pk, "cancelpaycodes"])
    page = client.get(url).content.decode()
    assert "1 pay code from this home&#x27;s statements works now" in page.replace("'", "&#x27;")
    done = client.post(cancel, follow=True).content.decode()
    assert "Pay codes canceled." in done and 'id="pay-codes"' not in done
    assert pay_codes.find(raw) is None
    event = AuditEvent.objects.get(action="pay_code.revoked")
    assert event.actor_id == on["board"].pk and event.metadata["reason"] == "board"
    assert "Nothing to cancel" in client.post(cancel, follow=True).content.decode()


def test_nobody_else_cancels_a_homes_codes(client, on):
    """An owner of any home gets nowhere; a board member not on their own home."""
    from core.conflicts import OwnMatterError

    _no_login(on)
    raw = pay_codes.issue(on["lot"])
    cancel = reverse("lot_ledger_action", args=[on["lot"].pk, "cancelpaycodes"])
    client.force_login(make_member())
    assert client.post(cancel).status_code in (403, 404)
    with system_access("t"):
        community.record_ownership(
            person=on["board"].person, lot=on["lot"], start_date=days_ago(3), actor=SYSTEM
        )
    with pytest.raises(OwnMatterError):
        pay_codes.cancel_all(on["board"], on["lot"])
    assert _live(on) == 1 and raw


def test_no_code_in_the_email_while_the_feature_is_off(w, monkeypatch):  # noqa: F811
    _no_login(w)
    sent = _email_send(w, monkeypatch)
    assert sent and "no sign-in needed" not in sent[0].body
    with system_access("t"):
        assert not StatementPayCode.objects.exists()


def test_no_code_in_the_email_when_nothing_is_due(on, monkeypatch):
    _no_login(on)
    with system_access("t"):
        from community.models import Account

        account = Account.objects.get(lot=on["lot"], closed_on__isnull=True)
    owed = ledger.balance(on["lot"].pk, account=account.pk)
    ledger.record_payment(
        lot=on["lot"], amount_cents=owed, received_on=timezone.localdate(), actor=on["board"]
    )
    sent = _email_send(on, monkeypatch)
    assert sent and "no sign-in needed" not in sent[0].body


def test_email_lines_never_pay_a_former_owners_account(on, monkeypatch):
    """SIR-501 holds for emails too: only the account open today."""
    from community.models import Account

    _no_login(on)
    with system_access("t"):
        old = Account.objects.get(lot=on["lot"], closed_on__isnull=True)
        Account.objects.filter(pk=old.pk).update(closed_on=timezone.localdate())
        Account.objects.create(lot=on["lot"], number="NEW-3", opened_on=timezone.localdate())
    assert pay_codes.email_lines(on["lot"], old.pk) == []
    with system_access("t"):
        assert not StatementPayCode.objects.exists()


def test_no_code_in_the_email_before_the_first_portal_charge(on, monkeypatch):
    """SIR-526: the pay page takes nothing before that day."""
    from ledger import go_live

    _no_login(on)
    day = timezone.localdate() + datetime.timedelta(days=9)
    monkeypatch.setattr(go_live, "before_first_charge", lambda on=None: day)
    for message in _email_send(on, monkeypatch):
        assert "no sign-in needed" not in message.body
    with system_access("t"):
        assert not StatementPayCode.objects.exists()


def test_someone_who_may_only_view_the_account_is_never_emailed_a_code(on, monkeypatch):
    _no_login(on)
    payer, viewer = _email_send(on, monkeypatch, second_may_pay=False)
    assert "no sign-in needed" in payer.body
    assert "no sign-in needed" not in viewer.body


def test_a_statement_sent_now_carries_a_code_only_for_todays_amount(on, monkeypatch):
    """The "send now" statement: one code for today's statement, none for a
    past period (it is not the amount due now)."""
    from types import SimpleNamespace

    from community.models import Account
    from ledger import statement_send

    _no_login(on)
    with system_access("t"):
        account = Account.objects.get(lot=on["lot"], closed_on__isnull=True)
    past = SimpleNamespace(lot=on["lot"], account=account, period="2026-01")
    assert statement_send._code_lines(past) == []
    now = SimpleNamespace(
        lot=on["lot"],
        account=account,
        period=statement_send.CURRENT,
        as_of=timezone.localdate(),
    )
    assert "Pay online, no sign-in needed:" in statement_send._code_lines(now)
    assert not statement_send._gets_code({"has_login": True, "may_pay": True})
    assert not statement_send._gets_code({"has_login": False, "may_pay": False})
    assert statement_send._gets_code({"has_login": False, "may_pay": True})


def test_a_sale_recorded_ahead_leaves_the_seller_their_code(on):
    """Stand-in SIR-502: the seller's account is still the one open today."""
    from community.models import Account

    _no_login(on)
    with system_access("t"):
        account = Account.objects.get(lot=on["lot"], closed_on__isnull=True)
        Account.objects.filter(pk=account.pk).update(
            closed_on=timezone.localdate() + datetime.timedelta(days=20)
        )
    raw = pay_codes.issue(on["lot"], account=account.pk)
    assert raw and pay_codes.find(raw) is not None


def test_the_email_with_a_code_never_says_paying_needs_an_invitation(on, monkeypatch):
    """Stand-in SIR-504."""
    monkeypatch.setattr(pay_codes, "signup_owners", lambda lot_id: [on["owner"].person])
    _no_login(on)
    payer, viewer = _email_send(on, monkeypatch, second_may_pay=False)
    assert "Ask the association for your invitation" not in payer.body
    assert "Ask the association for your invitation" in viewer.body


def test_the_email_encourages_signing_up_with_its_own_link(client, on, monkeypatch):
    """Owner 2026-12-22: "Make sure the email encourages the portal sign up"."""
    monkeypatch.setattr(pay_codes, "signup_owners", lambda lot_id: [on["owner"].person])
    _no_login(on)
    (payer, _second) = _email_send(on, monkeypatch)
    assert (
        "Activate your portal account" in payer.body
        and "Activating it is your choice" in payer.body
    )
    pay, sign_up = re.findall(r"https?://\S+/pay/code/\S+", payer.body)
    assert sign_up == pay + pay_codes.SIGNUP_LINK
    assert payer.portal_buttons == {pay: "Pay online", sign_up: "Activate my account"}
    page = client.get(sign_up)
    assert page.status_code == 302 and page.url == reverse("pay_guest_account")
    assert "Which owner are you?" in client.get(page.url).content.decode()
    # A household contact is not on that page (SIR-2052).
    assert "ask the association for an invitation" in payer.body
    pay_codes.cancel_all(on["board"], on["lot"])
    assert (
        "To activate your account, ask the association" in client.get(sign_up).content.decode()
    )  # SIR-2554: not only "that code doesn't work"


def test_the_email_asks_for_an_invitation_when_no_owner_can_start_there(on, monkeypatch):
    monkeypatch.setattr(pay_codes, "signup_owners", lambda lot_id: [])
    _no_login(on)
    body = _email_send(on, monkeypatch)[0].body
    assert pay_codes.SIGNUP_LINK not in body
    assert "Ask the association for your invitation" in body


# --- Catch-up #331 -------------------------------------------------------------------------


def _future_sale(w):  # noqa: F811
    """The home is sold ten days from now: the buyer's account is already on
    record with no closing date, but today's account is still the seller's."""
    from community.models import Account

    sale = timezone.localdate() + datetime.timedelta(days=10)
    with system_access("t"):
        old = Account.objects.get(lot=w["lot"], closed_on__isnull=True)
        Account.objects.filter(pk=old.pk).update(closed_on=sale)
        new = Account.objects.create(lot=w["lot"], number="NEXT-1", opened_on=sale)
    return old, new


def test_a_new_start_closes_the_codes_earlier_unpaid_checkout(client, on):
    from payments.models import CheckoutState

    _open(client, _code(on))
    client.post(reverse("pay_guest"), {"method": "bank"})
    client.post(reverse("pay_guest"), {"method": "debit"})
    first, second = _checkouts()
    assert first.state == CheckoutState.EXPIRED and second.state == CheckoutState.OPEN
    assert on["fake"].sessions[first.session_id]["status"] == "expired"
    assert on["fake"].sessions[second.session_id]["status"] == "open"
    with pytest.raises(AssertionError):
        on["fake"].pay(first.session_id, bank=True)


def test_an_earlier_checkout_already_paid_stops_a_second_one(client, on):
    _open(client, _code(on))
    client.post(reverse("pay_guest"), {"method": "debit"})
    (first,) = _checkouts()
    on["fake"].pay(first.session_id, funding="debit")
    row = pay_codes.find(_code(on))
    with pytest.raises(pay_codes.PayCodeError) as refused:
        pay_codes.start(row, "debit")
    assert str(refused.value) == pay_codes.STILL_OPEN
    first, second = _checkouts()
    assert second.state == "expired"  # the new page is closed; the paid one is recorded first
    assert on["fake"].sessions[second.session_id]["status"] == "expired"


def test_a_pay_code_checkout_carries_the_codes_own_account(client, on):
    """SIR-525."""
    raw = _code(on)
    row = pay_codes.find(raw)
    _open(client, raw)
    client.post(reverse("pay_guest"), {"method": "bank"})
    (checkout,) = _checkouts()
    assert row.account_id and checkout.account_id == row.account_id


def test_a_future_dated_sale_never_moves_the_code_to_the_buyers_account(on):
    """SIR-524."""
    old, _new = _future_sale(on)
    _code(on)
    with system_access("t"):
        assert StatementPayCode.objects.get().account_id == old.pk


def test_signed_in_checkout_and_autopay_use_todays_account_before_a_future_sale(on):
    """SIR-523."""
    from payments import autopay
    from payments import checkout as flow

    old, _new = _future_sale(on)
    assert autopay._current_account(on["lot"].pk).pk == old.pk
    _person, account = flow._person_and_account(on["owner"], on["lot"])
    assert account.pk == old.pk


def test_the_amount_due_reads_one_snapshot(monkeypatch):
    """The balance, processing payments and open charges are read in one
    REPEATABLE READ transaction; inside a caller's transaction, left as is."""
    import contextlib
    from types import SimpleNamespace

    from core import locks

    assert pay_codes.one_snapshot is locks.one_snapshot
    ran = []

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, sql):
            ran.append(sql)

    fake_db = SimpleNamespace(in_atomic_block=False, cursor=Cursor)
    monkeypatch.setattr(locks, "connections", {"default": fake_db})
    monkeypatch.setattr(locks.transaction, "atomic", lambda using: contextlib.nullcontext())
    with locks.one_snapshot():
        pass
    assert ran == ["SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"]
    ran.clear()
    fake_db.in_atomic_block = True
    with locks.one_snapshot():
        pass
    assert ran == []


# --- Catch-up #328 / #329 ------------------------------------------------------------------


def test_a_changed_amount_is_shown_before_it_is_paid(client, on):
    """SIR-506: the amount the page showed is checked again at Pay."""
    _open(client, _code(on))
    client.get(reverse("pay_guest"))
    response = client.post(reverse("pay_guest"), {"method": "bank", "shown": "9999"}, follow=True)
    assert "The amount due changed to $150.00" in response.content.decode()
    assert _checkouts() == []
    client.post(reverse("pay_guest"), {"method": "bank", "shown": "15000"})
    assert len(_checkouts()) == 1


def test_a_failed_pay_code_bank_payment_emails_the_homes_owners(client, on, monkeypatch):
    """SIR-503: nobody signed in, so the home's owners who chose email hear of it."""
    from payments import bank_status

    sent, texted = [], []
    monkeypatch.setattr("comms.notify.send_now", lambda to, **kw: sent.append(list(to)))
    monkeypatch.setattr(
        "ledger.notice_email.current_owner_recipients", lambda *ids: ["owner@example.com"]
    )
    monkeypatch.setattr("comms.texts.owner_logins", lambda *ids: {41, 42})
    monkeypatch.setattr(
        "comms.texts.payment_event",
        lambda about, *, user_ids, key, **kw: texted.append((about, set(user_ids))),
    )
    _open(client, _code(on))
    client.post(reverse("pay_guest"), {"method": "bank"})
    (checkout,) = _checkouts()
    assert bank_status.email_failed(checkout) is True
    assert sent == [["owner@example.com"]]
    assert texted == [("bank_failed", {41, 42})]
    monkeypatch.setattr("ledger.accounts.current_account_id", lambda lot_id: 999_999)
    assert bank_status.email_failed(checkout) is False  # after a sale: never the buyers
    assert texted[1:] == [("bank_failed", set())]


def test_a_board_seat_holder_is_never_signed_up_from_a_code(on, monkeypatch):
    from accounts import home_signup

    casey = _owner_without_login(on["lot"], "casey.seat@example.com")
    monkeypatch.setattr(home_signup, "holds_a_seat_office_or_role", lambda pk: pk == casey.pk)
    with pytest.raises(home_signup.HomeSignupError, match="board needs to invite you"):
        home_signup.start_from_pay_code(on["lot"].pk, casey.pk, [casey.pk])


def test_a_refused_sign_up_shows_its_reason_and_does_not_count(client, on, monkeypatch):
    """SIR-003: a refusal that says to ask the board, and only a started sign-up counts."""
    from accounts import services

    casey = _owner_without_login(on["lot"], "casey.refused@example.com")

    def refuse(**kw):
        raise services.InvitationError("That email address already belongs to a login.")

    monkeypatch.setattr(services, "create_invitation", refuse)
    _open(client, _code(on))
    page = client.post(reverse("pay_guest_account"), {"owner": str(casey.pk)}).content.decode()
    # A neutral refusal: never what was found about the address (stand-in SIR-523).
    assert "Please ask the board" in page and "already belongs to a login" not in page
    assert "Pick your name" not in page
    assert not AuditEvent.objects.filter(action="pay_code.signup_started").exists()


def test_a_pending_invitation_is_checked_again_under_the_persons_lock(on):
    """#331: the board's invitation made after the first check is never cancelled."""
    from unittest import mock

    from accounts.services import PENDING_KEPT, InvitationError, create_invitation

    casey = _owner_without_login(on["lot"], "casey.lock@example.com")
    with mock.patch("accounts.tasks.send_invitation.defer"):
        create_invitation(person=casey, actor=on["board"])
        with pytest.raises(InvitationError, match=PENDING_KEPT[:20]):
            create_invitation(person=casey, actor=SYSTEM, keep_pending=True)


def test_a_service_page_count_makes_no_code_and_its_sent_copy_records_the_mailing(on, monkeypatch):
    """SIR-512: only the copy the print-and-mail service is sent makes a code,
    and pay_code.issued names the mailing and who printed it (0.159 review SEC-003)."""
    from types import SimpleNamespace

    from comms import paper_statements
    from core import sole_board

    _no_login(on)
    monkeypatch.setattr(paper_statements, "letter_account", lambda m, x: None)
    monkeypatch.setattr(paper_statements, "_opening_on", lambda m: None)
    monkeypatch.setattr("comms.paper_fee.letter_words", lambda m, x: ())

    class M:
        pk = 77
        created_by = on["board"]

    letter = {"lot": on["lot"], "owner_names": "A", "address": "1", "index": 0}
    paper_statements.statement_part(M(), letter)
    with system_access("t"):
        assert not StatementPayCode.objects.exists()
    paper_statements.statement_part(M(), letter, final=True)
    with system_access("t"):
        assert StatementPayCode.objects.count() == 1
    # The worker's send: nobody printed it, and the mailing's own record names the sender.
    event = AuditEvent.objects.get(action="pay_code.issued")
    assert event.actor_id is None and event.metadata["mailing_id"] == 77
    printer = make_member()
    with sole_board.serving(SimpleNamespace(user=printer)):
        paper_statements.statement_part(M(), letter, final=True)
    event = AuditEvent.objects.filter(action="pay_code.issued").latest("pk")
    assert event.actor_id == printer.pk and event.metadata["mailing_id"] == 77


def test_a_short_name_is_first_name_and_last_initial():
    assert pay_codes.short_name("Casey Morgan") == "Casey M."
    assert pay_codes.short_name("Casey Lee Morgan") == "Casey M."
    assert pay_codes.short_name("Casey") == "Casey"
    assert pay_codes.short_name("") == "Owner"


def test_the_return_page_outlives_the_pay_code_marker_but_starts_nothing(client, on):
    """#331: an expired marker cleared in another tab no longer takes the return page
    with it; the return page never lets the session pay again."""
    _open(client, _code(on))
    client.post(reverse("pay_guest"), {"method": "bank"})
    (checkout,) = _checkouts()
    session = client.session
    session.pop(pay_codes.SESSION_KEY)
    session.save()
    back = reverse("pay_guest_return", args=[checkout.pk])
    assert client.get(back).status_code == 200
    assert client.get(reverse("pay_guest"))["Location"] == reverse("pay_code")
    session = client.session
    session[pay_codes.RETURN_KEY] = {str(checkout.pk): 1}  # past
    session.save()
    assert client.get(back).status_code == 404


# --- Stand-in round 4 (SIR-521/522/526/527) ------------------------------------------------


def test_a_start_that_finds_a_newer_one_closes_its_own_page(on, monkeypatch):
    """SIR-526: two starts a moment apart: the newest page is the only payable one."""
    from payments.models import CheckoutState

    row = pay_codes.find(_code(on))
    real = pay_codes._only_the_newest
    calls = []

    def later(mine, **kwargs):
        if not calls:
            calls.append(mine.pk)
            pay_codes.start(row, "debit")  # a second start lands before the first's sweep
        return real(mine, **kwargs)

    monkeypatch.setattr(pay_codes, "_only_the_newest", later)
    with pytest.raises(pay_codes.PayCodeError, match="Another payment for this home"):
        pay_codes.start(row, "bank")
    first, second = _checkouts()
    assert first.state == CheckoutState.EXPIRED and second.state == CheckoutState.OPEN
    assert on["fake"].sessions[first.session_id]["status"] == "expired"


def test_a_refused_start_never_closes_the_open_page(client, on):
    """SIR-527: nothing is expired before the new page exists."""
    from payments.models import CheckoutState

    _open(client, _code(on))
    client.post(reverse("pay_guest"), {"method": "bank"})
    client.post(reverse("pay_guest"), {"method": "bank", "shown": "1"})  # refused: changed
    (first,) = _checkouts()
    assert first.state == CheckoutState.OPEN
    assert on["fake"].sessions[first.session_id]["status"] == "open"


def test_an_older_page_stripe_cannot_find_does_not_block_once_past_its_time(client, on):
    """SIR-522: a page Stripe no longer knows, past its time, doesn't hold up the new
    payment; it stays open for the poller, which tells the board (SIR-508). One made
    under other keys is left alone."""
    from payments.models import CheckoutState

    _open(client, _code(on))
    client.post(reverse("pay_guest"), {"method": "bank"})
    (first,) = _checkouts()
    del on["fake"].sessions[first.session_id]
    with system_access("t"):
        PendingCheckout.objects.filter(pk=first.pk).update(
            expires_at=timezone.now() - datetime.timedelta(minutes=1)
        )
    client.post(reverse("pay_guest"), {"method": "bank"})
    first, second = _checkouts()
    assert first.state == CheckoutState.OPEN and second.state == CheckoutState.OPEN
    with system_access("t"):
        PendingCheckout.objects.filter(pk=second.pk).update(livemode=True)
    client.post(reverse("pay_guest"), {"method": "debit"})
    *_, third = _checkouts()
    assert third.state == CheckoutState.OPEN
    with system_access("t"):
        assert PendingCheckout.objects.get(pk=second.pk).state == CheckoutState.OPEN


def test_make_my_account_never_offers_a_seat_holder(client, on, monkeypatch):
    """SIR-004/SIR-528: a seat, office or role holder is invited by the board itself."""
    from accounts import home_signup

    casey = _owner_without_login(on["lot"], "casey.offer@example.com")
    raw = _code(on)
    assert casey in pay_codes.signup_owners(pay_codes.find(raw).lot_id)
    monkeypatch.setattr(home_signup, "holds_a_seat_office_or_role", lambda pk: pk == casey.pk)
    assert casey not in pay_codes.signup_owners(pay_codes.find(raw).lot_id)


def test_the_return_page_without_the_marker_offers_no_dead_links(client, on):
    """SIR-529."""
    _owner_without_login(on["lot"], "casey.links@example.com")
    _open(client, _code(on))
    client.post(reverse("pay_guest"), {"method": "bank"})
    (checkout,) = _checkouts()
    back = reverse("pay_guest_return", args=[checkout.pk])
    page = client.get(back).content.decode()
    assert reverse("pay_guest_account") in page and reverse("pay_guest") in page
    session = client.session
    session.pop(pay_codes.SESSION_KEY)
    session.save()
    page = client.get(back).content.decode()
    assert reverse("pay_guest_account") not in page
    assert f'href="{reverse("pay_guest")}"' not in page


def test_a_pay_code_failure_email_speaks_to_the_homes_owners(client, on, monkeypatch):
    """SIR-530: not "your" payment, and a way to pay without a login."""
    from payments import bank_status

    sent = []
    monkeypatch.setattr("comms.notify.send_now", lambda to, **kw: sent.append(kw))
    monkeypatch.setattr(
        "ledger.notice_email.current_owner_recipients", lambda *ids: ["owner@example.com"]
    )
    _open(client, _code(on))
    client.post(reverse("pay_guest"), {"method": "bank"})
    (checkout,) = _checkouts()
    bank_status.email_failed(checkout)
    (mail_kw,) = sent
    assert mail_kw["subject"].endswith("A bank payment for your home didn't go through")
    assert "Your bank payment" not in mail_kw["body"]
    assert pay_codes.entry_url() in mail_kw["body"]


def test_an_older_page_with_no_answer_stays_open_for_the_poller(client, on, monkeypatch):
    """Stand-in SIR-502: past its time but the provider can't be asked: it may
    have been paid just before, so it is never closed here."""
    from payments import stripe_api
    from payments.models import CheckoutState

    _open(client, _code(on))
    client.post(reverse("pay_guest"), {"method": "bank"})
    (first,) = _checkouts()
    with system_access("t"):
        PendingCheckout.objects.filter(pk=first.pk).update(
            expires_at=timezone.now() - datetime.timedelta(minutes=1)
        )

    def down(*args, **kwargs):
        raise stripe_api.StripeError(503)

    monkeypatch.setattr(stripe_api, "expire_checkout_session", down)
    monkeypatch.setattr(stripe_api, "retrieve_checkout_session", down)
    with pytest.raises(pay_codes.PayCodeError) as refused:
        pay_codes.start(pay_codes.find(_code(on)), "bank")
    assert str(refused.value) == pay_codes.STILL_OPEN
    first, _second = _checkouts()
    assert first.state == CheckoutState.OPEN


def test_two_owners_with_the_same_short_name_are_told_apart():
    """Stand-in SIR-004."""
    from types import SimpleNamespace

    def named(*people):
        return pay_codes.short_names(
            [
                SimpleNamespace(pk=n, display_name=name, email=email)
                for n, (name, email) in enumerate(people, start=1)
            ]
        )

    names = named(
        ("Casey Morgan", "casey@example.com"),
        ("Casey Mills", "mills@example.com"),
        ("Robin Lake", "robin@example.com"),
    )
    assert names[3] == "Robin L."
    assert names[1].startswith("Casey M. (c") and names[2].startswith("Casey M. (m")
    assert "casey@example.com" not in names[1]
    family = named(("Casey Mills Sr.", "c1@example.com"), ("Casey Mills Jr.", "c2@example.com"))
    assert family == {1: "Casey M. Sr.", 2: "Casey M. Jr."}
    alike = named(("Casey Mills", "casey@example.com"), ("Casey Moore", "cmoore@example.com"))
    assert len(set(alike.values())) == 2 and "moore" not in alike[2]
    same = named(("Casey Mills", "casey@example.com"), ("Casey Mills", "casey@example.com"))
    assert len(set(same.values())) == 2
    # A short mailbox name is never shown whole (0.159 review SEC-002).
    short = named(("Casey Mills", "cam@example.com"), ("Casey Moore", "cat@example.com"))
    assert len(set(short.values())) == 2
    assert not any("ca" in name.lower().split("(")[1] for name in short.values())


def test_a_failure_email_never_links_the_pay_page_while_it_is_off(on):
    """Stand-in SIR-506."""
    from payments import bank_status

    assert pay_codes.entry_url() in bank_status._code_pay_lines(on["lot"].pk)
    FeatureSetting.objects.filter(key=pay_codes.FEATURE).update(enabled=False)
    assert pay_codes.entry_url() not in bank_status._code_pay_lines(on["lot"].pk)


def test_yearly_autopay_is_refused_before_any_details_once_a_sale_is_on_record(on):
    """Stand-in SIR-505; monthly stays possible until the sale (#457 BUG-009)."""
    from payments import autopay

    FeatureSetting.objects.update_or_create(key="autopay", defaults={"enabled": True})
    _future_sale(on)
    with pytest.raises(autopay.AutopayError, match="sale of this home"):
        autopay.start_setup(
            on["owner"], on["lot"], method_type="card", schedule=autopay.ANNUAL, annual_month=6
        )


def test_a_payment_recorded_while_the_page_was_made_closes_the_page(on, monkeypatch):
    """Stand-in SIR-951: the amount due is read again once the page exists, so a page
    never stays payable at an amount that a check recorded meanwhile already paid."""
    from payments import stripe_api
    from payments.models import CheckoutState

    real = stripe_api.create_checkout_session
    row = pay_codes.find(_code(on))
    due, _ids = pay_codes.amount_due(row)

    def create(*args, **kwargs):
        ledger.record_payment(
            lot=on["lot"],
            amount_cents=due,
            received_on=timezone.localdate(),
            reference="CHK-951",
            actor=on["board"],
        )
        return real(*args, **kwargs)

    monkeypatch.setattr(stripe_api, "create_checkout_session", create)
    with pytest.raises(pay_codes.PayCodeError, match="Nothing is due"):
        pay_codes.start(row, "bank")
    (page,) = _checkouts()
    assert page.state == CheckoutState.EXPIRED
    assert on["fake"].sessions[page.session_id]["status"] == "expired"


# --- Catch-up #345, #329 SIR-515, #331, #457 SIR-536 -----------------------------------------


def test_a_code_stops_once_an_owner_signs_up(client, w):  # noqa: F811
    """#345: codes printed before the sign-up kept working until they expired."""
    from django.contrib.auth import get_user_model

    FeatureSetting.objects.create(key=pay_codes.FEATURE, enabled=True)
    _no_login(w)
    raw = pay_codes.issue(w["lot"])
    assert pay_codes.find(raw) is not None
    assert reverse("pay_guest") in _open(client, raw)["Location"]
    get_user_model().objects.filter(pk=w["owner"].pk).update(is_active=True)
    assert pay_codes.home_has_login(w["lot"].pk)
    assert pay_codes.find(raw) is None
    client.post(reverse("pay_guest"), {"method": "bank"})  # the session already open
    assert _checkouts() == []


def test_an_address_that_bounces_is_not_offered_an_account(on, monkeypatch):
    """#329 SIR-515: the invitation went nowhere and blocked later tries."""
    from comms import bounces

    casey = PersonFactory(email="casey@example.com")
    record_ownership(lot=on["lot"], person=casey, start_date=days_ago(30), actor=SYSTEM)
    row = pay_codes.find(_code(on))
    assert casey in pay_codes.signup_owners(row.lot_id)
    monkeypatch.setattr(bounces, "bouncing", lambda person: [{"address": "other@example.com"}])
    assert casey in pay_codes.signup_owners(row.lot_id)
    monkeypatch.setattr(bounces, "bouncing", lambda person: [{"address": "Casey@example.com"}])
    assert casey not in pay_codes.signup_owners(row.lot_id)


def test_a_sale_during_the_receipt_never_emails_the_buyer(on, monkeypatch):
    """#331: only people of the payment's own account hear about it."""
    from ledger import notice_email

    old, new = _future_sale(on)
    mine = notice_email.account_recipients(old.pk)
    monkeypatch.setattr(notice_email, "recipients", lambda lot_id: [*mine, "buyer@example.com"])
    assert notice_email.current_owner_recipients(on["lot"].pk, old.pk) == mine
    assert notice_email.current_owner_recipients(on["lot"].pk, new.pk) == []


def test_a_statement_before_the_first_charge_says_from_when_to_pay_online(on, monkeypatch):
    """#457 SIR-536."""
    from ledger import go_live, letters

    _no_login(on)
    assert letters._pay_page_block().caption[0] == "**Pay online: no sign-in needed**"
    day = datetime.date(2027, 4, 1)
    monkeypatch.setattr(go_live, "before_first_charge", lambda on=None: day)
    words = "**Pay online from April 1, 2027: "
    assert letters._pay_page_block().caption[0].startswith(words)
    assert letters._pay_code_block(on["lot"]).caption[0].startswith(words)
    assert letters._pay_online(on["lot"]).caption[0].startswith(words)


def test_a_sign_in_reset_never_brings_a_stopped_code_back(w):  # noqa: F811
    """0.161 review SEC-001: signed up, then the sign-in methods were reset."""
    from django.contrib.auth import get_user_model

    from audit.services import record_event

    FeatureSetting.objects.create(key=pay_codes.FEATURE, enabled=True)
    _no_login(w)
    raw = pay_codes.issue(w["lot"])
    assert pay_codes.find(raw) is not None
    owner = get_user_model().objects.get(pk=w["owner"].pk)
    record_event("mfa.authenticator_added", actor=owner, target=owner, metadata={})
    assert not pay_codes.home_has_login(w["lot"].pk)
    assert pay_codes.find(raw) is None
    assert pay_codes.find(pay_codes.issue(w["lot"])) is not None  # the next statement's works


def test_a_code_mailed_before_the_first_charge_lasts_from_that_day(on, monkeypatch):
    """0.161 review SIR-3504: it ran out before the day the statement says to pay."""
    from ledger import go_live

    first = timezone.localdate() + datetime.timedelta(days=100)
    with monkeypatch.context() as patch:
        patch.setattr(go_live, "before_first_charge", lambda on=None: first)
        raw = _code(on)
    row = pay_codes.find(raw)
    assert timezone.localdate(row.expires_at) >= first + datetime.timedelta(days=59)


def test_a_code_opens_the_pay_page_for_a_home_with_no_login(client, w):  # noqa: F811
    """0.161 review SIR-501: the check for a sign-up since was refused, a server error."""
    FeatureSetting.objects.create(key=pay_codes.FEATURE, enabled=True)
    _no_login(w)
    page = client.get(pay_codes.open_url(pay_codes.issue(w["lot"])), follow=True)
    assert page.status_code == 200
    assert pay_codes.home_words(pay_codes.find(pay_codes.issue(w["lot"]))) in page.content.decode()


# --- Catch-up #462 and #464 -----------------------------------------------------------------


def _closed_pages():
    return list(AuditEvent.objects.filter(action="payments.pay_code_pages_closed").order_by("id"))


def test_closing_the_homes_older_pages_is_audited(on):
    """EXP-002: which checkouts a new start closed, and whether it was itself refused."""
    row = pay_codes.find(_code(on))
    pay_codes.start(row, "debit")
    assert _closed_pages() == []
    pay_codes.start(row, "bank")
    first, second = _checkouts()
    (event,) = _closed_pages()
    assert event.metadata["closed_ids"] == str(first.pk)
    assert event.metadata["checkout_id"] == second.pk and event.metadata["refused"] is False


def test_a_refused_start_is_audited_with_its_own_page(on, monkeypatch):
    row = pay_codes.find(_code(on))
    monkeypatch.setattr(pay_codes, "_settled_due", lambda _row: 1)
    with pytest.raises(pay_codes.PayCodeError, match="amount due changed"):
        pay_codes.start(row, "debit")
    (mine,) = _checkouts()
    (event,) = _closed_pages()
    assert event.metadata["closed_ids"] == str(mine.pk) and event.metadata["refused"] is True


def test_a_newer_start_whose_page_fails_leaves_the_older_page_open(on, monkeypatch):
    """#464: a second start still waiting for its page doesn't close the first's."""
    from payments.models import CheckoutState

    row = pay_codes.find(_code(on))
    real = pay_codes._only_the_newest

    def meanwhile(mine, **kw):
        with system_access("t"):  # a second start's row, its page not made yet
            other = PendingCheckout.objects.get(pk=mine.pk)
            other.pk, other.nonce, other.session_id = None, "f" * 64, ""
            other._state.adding = True
            other.save()
        return real(mine, **kw)

    monkeypatch.setattr(pay_codes, "_only_the_newest", meanwhile)
    pay_codes.start(row, "debit")
    first, _second = _checkouts()
    assert first.state == CheckoutState.OPEN
    assert on["fake"].sessions[first.session_id]["status"] == "open"


def test_the_amount_is_read_until_two_reads_agree(monkeypatch):
    """SIR-985: a bank payment settling between the reads gives one wrong amount."""
    reads = iter([(9_000, []), (5_000, []), (5_000, [])])
    monkeypatch.setattr(pay_codes, "amount_due", lambda _row: next(reads))
    assert pay_codes._settled_due(None) == 5_000


def test_a_newer_start_is_never_expired_by_an_older_one(on, monkeypatch):
    """#510: the second start got its page between the older one's two readings."""
    from django.db.models import QuerySet

    row = pay_codes.find(_code(on))
    real, exists, expired = pay_codes._only_the_newest, QuerySet.exists, []

    def meanwhile(mine, **kw):
        with system_access("t"):
            other = PendingCheckout.objects.get(pk=mine.pk)
            other.pk, other.nonce, other.session_id = None, "f" * 64, ""
            other._state.adding = True
            other.save()

        def seen(queryset):
            found = exists(queryset)
            if queryset.model is PendingCheckout and not expired:
                expired.append("read")
                PendingCheckout.objects.unscoped("t").filter(pk=other.pk).update(
                    session_id="cs_test_newer"
                )
            return found

        monkeypatch.setattr(QuerySet, "exists", seen)
        monkeypatch.setattr(
            pay_codes, "_expire_at_stripe", lambda c: expired.append(c.pk) or "expired"
        )
        return real(mine, **kw)

    monkeypatch.setattr(pay_codes, "_only_the_newest", meanwhile)
    pay_codes.start(row, "debit")
    assert expired == ["read"]
