"""Pay codes on paper statements (D-PAY-CODE, owner 2026-12-19): pay a home's
amount due without signing in, nudged toward an account. A fake stands in for
api.stripe.com: nothing here reaches the network."""

from __future__ import annotations

import datetime
import re

import pytest
from django.core import mail
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.services import record_ownership
from community.tests.factories import PersonFactory, days_ago
from core.models import FeatureSetting
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import services as ledger
from payments import pay_codes
from payments.models import PendingCheckout, StatementPayCode, StripePayment
from payments.tests.test_stripe import fake, w  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.fixture
def on(w):  # noqa: F811
    FeatureSetting.objects.create(key=pay_codes.FEATURE, enabled=True)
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
    assert "and type the pay code from a mailed statement" in str(paras)
    with system_access("t"):
        assert StatementPayCode.objects.count() == 1


def test_no_pay_code_on_statements_while_off(w):  # noqa: F811
    from ledger import letters

    paras, _ = letters.statement_paragraphs(w["lot"], mailed=True, pay_code=True)
    assert "no sign-in needed" not in str(paras)
    with system_access("t"):
        assert not StatementPayCode.objects.exists()


# --- Make my account -----------------------------------------------------------------------


def _owner_without_login(lot, email=""):
    person = PersonFactory(email=email)
    record_ownership(lot=lot, person=person, start_date=days_ago(1), actor=SYSTEM)
    return person


def test_make_my_account_lists_only_this_homes_owners_without_a_login(client, on):
    casey = _owner_without_login(on["lot"], "casey.morgan@example.com")
    elsewhere = _owner_without_login(on["other_lot"], "far.away@example.com")
    _open(client, _code(on))
    page = client.get(reverse("pay_guest")).content.decode()
    assert 'data-testid="guest-make-account"' in page
    page = client.get(reverse("pay_guest_account")).content.decode()
    assert casey.display_name in page
    assert elsewhere.display_name not in page
    with system_access("t"):
        assert on["owner"].person.display_name not in page  # already has a login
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

    with pytest.raises(home_signup.HomeSignupError, match="Ask the board for a sign-up letter"):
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
    with pytest.raises(home_signup.HomeSignupError, match="Ask the board for a sign-up letter"):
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
    assert "Several sign-ups" in last.content.decode()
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
    assert "Type the pay code from your latest paper statement." in page
    assert "code pays" not in page and "only lets you pay" not in page  # shorter (2026-12-20)
    paras, _ = letters.statement_paragraphs(on["lot"], mailed=True, pay_code=True)
    # Owner 2026-12-20: fewer words; the statement only says to keep it private.
    assert "Keep this code private" in str(paras) and "code pays" not in str(paras)


# --- Emailed statements of a home with no sign-in (catch-up #419 BUG-003) -------------------


def _email_send(on, monkeypatch, *, has_login=False, second_may_pay=True, codes=True):
    """Send this month's statement email to two of the home's people (both
    stand-ins for the owners on record) and return the messages."""
    from community.models import Account
    from ledger import statement_email

    monkeypatch.setattr(pay_codes, "EMAIL_CODES", codes)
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


def test_no_code_in_any_email_until_the_owner_agrees(on, monkeypatch):
    """0.158.0: built, but switched off; a mailed statement's code is not affected."""
    assert pay_codes.EMAIL_CODES is False
    _no_login(on)
    sent = _email_send(on, monkeypatch, codes=False)
    assert sent and "no sign-in needed" not in sent[0].body
    with system_access("t"):
        assert not StatementPayCode.objects.exists()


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

    monkeypatch.setattr(pay_codes, "EMAIL_CODES", True)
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

    monkeypatch.setattr(pay_codes, "EMAIL_CODES", True)
    _no_login(on)
    with system_access("t"):
        account = Account.objects.get(lot=on["lot"], closed_on__isnull=True)
    past = SimpleNamespace(lot=on["lot"], account=account, period="2026-01")
    assert statement_send._code_lines(past) == []
    now = SimpleNamespace(lot=on["lot"], account=account, period=statement_send.CURRENT)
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
    _no_login(on)
    payer, viewer = _email_send(on, monkeypatch, second_may_pay=False)
    assert "see your account or pay online" not in payer.body
    assert "see your account or pay online" in viewer.body
