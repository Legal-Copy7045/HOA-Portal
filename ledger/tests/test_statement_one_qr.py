"""One QR code per statement, and an email nudge that fits the home (owner
2026-12-20): "every printed statement/mailed statement should include a QR
code that either takes them to login to pay (if there's an active account),
or to the /pay page"; the email box never sends a home without an account
somewhere it can't use. Fictional data only."""

from __future__ import annotations

from unittest import mock

import pytest
from django.utils import timezone

from community.models import CommunityProfile
from core import pdf
from core.models import FeatureSetting
from core.scoping import system_access
from ledger import letters
from payments import pay_codes
from payments.models import StatementPayCode
from payments.tests.test_stripe import fake, w  # noqa: F401

pytestmark = pytest.mark.django_db

CONTACT = "board@lakeview.example.org"


@pytest.fixture
def home(w, settings):  # noqa: F811
    settings.PORTAL_BASE_URL = "https://www.example.org"
    CommunityProfile.objects.filter(pk=CommunityProfile.get().pk).update(
        signin_help_contact=CONTACT
    )
    return w


@pytest.fixture
def codes_on(home):
    FeatureSetting.objects.create(key=pay_codes.FEATURE, enabled=True)
    return home


def _login(value: bool):
    return mock.patch.object(pay_codes, "home_has_login", return_value=value)


def _qrs(paras) -> list:
    return [p for st, p in paras if st == "qr"]


def _box(paras):
    boxes = [p for st, p in paras if st == "prefer_email"]
    assert len(boxes) == 1
    return boxes[0]


def _box_words(box) -> str:
    return " ".join(t for *_x, t, _s in box.lines())


def _codes() -> int:
    with system_access("t"):
        return StatementPayCode.objects.count()


@pytest.mark.parametrize("login", [True, False])
def test_a_mailed_statement_carries_exactly_one_qr_code(codes_on, login):
    with _login(login):
        paras, _ = letters.statement_paragraphs(codes_on["lot"], mailed=True, pay_code=True)
    assert len(_qrs(paras)) == 1
    assert _box(paras).modules == ()  # the email box adds no second code


def test_a_home_with_an_account_scans_to_sign_in_and_pay(codes_on):
    from payments.services import statement_pay_url

    with _login(True):
        paras, _ = letters.statement_paragraphs(codes_on["lot"], mailed=True, pay_code=True)
    from core.qr import matrix

    assert _qrs(paras)[0].modules == matrix(statement_pay_url(codes_on["lot"]))
    assert _codes() == 0
    words = _box_words(_box(paras))
    assert "sign in and choose email notices" in words and "example.org/email" in words
    # The paper copy may reach a co-owner who has no sign-in (SIR-502).
    assert "No sign-in yet" in words and "No account needed" not in words


def test_a_home_without_an_account_scans_to_the_pay_page_with_its_code(codes_on):
    with _login(False):
        paras, _ = letters.statement_paragraphs(codes_on["lot"], mailed=True, pay_code=True)
    qr = _qrs(paras)[0]
    assert "no sign-in needed" in qr.caption[0]
    # The address and the code are what stands out (owner 2026-12-23).
    (go, address), (yours, code) = qr.steps
    assert (go, address, yours) == ("Scan, or go to", "example.org/pay", "Your pay code")
    assert len(code) == 19 and code.count("-") == 3
    assert _codes() == 1


def test_a_copy_without_a_code_still_points_to_the_pay_page(codes_on):
    """A preview or a copy the board prints for the home has no code
    (SIR-001/SIR-505), but a home without an account still gets /pay."""
    from core.qr import matrix

    with _login(False):
        paras, _ = letters.statement_paragraphs(codes_on["lot"], mailed=True, pay_code=False)
    qr = _qrs(paras)[0]
    assert qr.modules == matrix(pay_codes.entry_url())
    words = " ".join(qr.words)
    assert "example.org/pay" in words
    # It never promises a code the owner may not have (review SIR-501).
    assert "from your latest statement" in words and f"No code? Contact {CONTACT}" in words
    assert _codes() == 0


def test_an_emailed_statement_to_a_home_without_an_account_points_to_the_pay_page(codes_on):
    """Signing in leads nowhere without an account (review SIR-504); an
    emailed copy never carries a code of its own."""
    from core.qr import matrix

    with _login(False):
        paras, _ = letters.statement_paragraphs(codes_on["lot"], mailed=False)
    assert [q.modules for q in _qrs(paras)] == [matrix(pay_codes.entry_url())]
    assert _codes() == 0


def test_a_former_owners_statement_never_points_to_the_pay_page(codes_on):
    from community.models import Account

    with system_access("t"):
        old = Account.objects.get(lot=codes_on["lot"], closed_on__isnull=True)
        Account.objects.filter(pk=old.pk).update(closed_on=timezone.localdate())
        Account.objects.create(lot=codes_on["lot"], number="NEW-2", opened_on=timezone.localdate())
    with _login(False):
        paras, _ = letters.statement_paragraphs(
            codes_on["lot"], mailed=True, pay_code=True, account=old.pk
        )
    assert all("no sign-in needed" not in q.caption[0] for q in _qrs(paras))
    assert _codes() == 0
    # The box is not worded from the buyers' sign-ins (review SIR-503).
    assert _box(paras).audience == ""


def test_while_pay_codes_are_off_every_home_scans_to_sign_in(home):
    with _login(False):
        paras, _ = letters.statement_paragraphs(home["lot"], mailed=True, pay_code=True)
    qr = _qrs(paras)
    assert len(qr) == 1 and "no sign-in needed" not in qr[0].caption[0]


def test_a_home_without_an_account_is_told_to_email_the_board(codes_on):
    with _login(False):
        paras, _ = letters.statement_paragraphs(codes_on["lot"], mailed=True, pay_code=True)
    box = _box(paras)
    words = _box_words(box)
    assert "No account needed" in words and CONTACT in words
    assert "sign in" not in words.lower()
    assert box.modules == ()


def test_the_invitation_route_is_offered_second_while_letters_are_on(codes_on):
    from core import features

    features.set_feature("paper_invitations", True, actor=codes_on["board"])
    with _login(False):
        box = pdf.prefer_email_block("statement", lot=codes_on["lot"])
    words = _box_words(box)
    assert words.index(CONTACT) < words.index("invitation letter's code")
    ops = pdf._prefer_email_ops(box, pdf.MARGIN, 400, pdf.PAGE_W - 2 * pdf.MARGIN)
    assert "..." not in "\n".join(ops)  # every line fits


def test_with_no_contact_set_the_box_still_names_someone(codes_on):
    CommunityProfile.objects.filter(pk=CommunityProfile.get().pk).update(
        signin_help_contact="", letter_contact=""
    )
    with _login(False):
        box = pdf.prefer_email_block("statement", lot=codes_on["lot"])
    assert "a board member" in _box_words(box)


def test_an_emailed_statement_to_a_home_without_an_account_names_the_board(codes_on):
    with _login(False):
        paras, _ = letters.statement_paragraphs(codes_on["lot"], mailed=False)
    text = str(paras)
    assert "use Ask the board" not in text and CONTACT in text
    with _login(True):
        paras, _ = letters.statement_paragraphs(codes_on["lot"], mailed=False)
    assert "use Ask the board" in str(paras)


def test_a_letter_with_no_home_keeps_both_routes_and_its_code(home):
    box = pdf.prefer_email_block("letter")
    words = _box_words(box)
    assert box.audience == "" and box.modules
    assert "sign in" in words and "No sign-in yet" in words
    assert "management office" not in words  # self-managed: the board


def test_an_unknown_audience_is_refused():
    with pytest.raises(ValueError):
        pdf.PreferEmailBox(address="example.org/email", audience="someone")
