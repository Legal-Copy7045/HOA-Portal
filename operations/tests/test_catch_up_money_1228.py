"""Leftover fixes in vendor charges, claims and mailing prices, each named by the issue it
closes. Fictional data only."""

from types import SimpleNamespace

import pytest
from django.urls import reverse

from comms import mail_prices as mp
from comms.tests.test_mail_prices import post, w  # noqa: F401 (fixtures)
from comms.tests.test_postgrid_trueup import _sent
from community import services as community
from operations import authorize, services, standing, use_charges
from operations import certificate_reader as reader
from operations import reimbursements as rb
from operations import vendor_checks as vc
from operations.models import Vendor
from operations.tests import test_use_charges as uses
from operations.tests.test_claim_credit import _claim
from operations.tests.test_claim_credit import w as claims  # noqa: F401 (fixture)
from operations.tests.test_co_owner_claims import WORDS, _check, _reserved
from operations.tests.test_use_charges import w as charges  # noqa: F401 (fixture)

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("words", ["Fed. ID No.", "SS No.", "SS number", "Fed ID"])
def test_a_tax_number_behind_a_shortened_name_is_known(words):
    """#744: "Fed. ID No." let a W-9 through to be read."""
    assert reader.NAMED_NUMBER.search(f"{words} 000000000")


# --- Claims -------------------------------------------------------------------------------------


def test_a_co_owner_who_may_only_decline_sees_that_form(client, claims):  # noqa: F811
    """#759: the page hid it with the approval that waits for another member."""
    claim = _claim(claims, who="member", cents=600_000, approve=False)
    rb.approve(claim, actor=claims.board2)
    client.force_login(claims.spouse)
    url = reverse("reimbursement_detail", args=[claim.pk])
    step = [reverse("reimbursement_action", args=[claim.pk, s]) for s in ("approve", "decline")]
    page = client.get(url).content.decode()
    assert not any(s in page for s in step)  # another member can do either
    _reserved(claims, "reimbursement.approve")
    page = client.get(url).content.decode()
    assert WORDS in page and step[0] not in page and step[1] in page
    client.post(step[1], {"note": "Not ours"})
    assert rb.state(claim)["status"] == "declined"


def test_a_check_is_not_voided_without_the_word_to_its_holder(claims, monkeypatch):  # noqa: F811
    """#759: a failure in between left the claimant with a check nobody honors."""
    check = _check(claims, _claim(claims))

    def broken(*args):
        raise RuntimeError("no")

    monkeypatch.setattr(vc, "_tell_voided", broken)
    with pytest.raises(RuntimeError):
        vc.void_check(check, reason="Lost", actor=claims.board2)
    assert vc.status(check) == "issued"


# --- Vendor charges and mailing prices ----------------------------------------------------------


def test_a_price_rule_saved_unchanged_keeps_what_was_learned(w, post):  # noqa: F811
    """#786: a new note on the rule dropped the price learned from the charges."""

    def save(cents, note=""):
        community.set_rule(
            key="print_mail.letter_cents",
            value=str(cents),
            citation="Price list",
            notes=note,
            actor=w["board"],
        )

    save(108)
    post.turn_on(tolerance_cents=5_00)
    post({"letter": 100}, 110_00)
    assert mp.current()["letter"] == 1100
    save(108, "Checked in December")
    assert mp.current()["letter"] == 1100
    save(109)
    assert mp.current()["letter"] == 1090


def test_an_interest_in_the_vendor_since_the_send_stops_its_invoice(w, settings, monkeypatch):  # noqa: F811
    """#786: what was authorized while the vendor waited was approved whatever happened since."""
    vendor = Vendor.objects.create(name="PostGrid", active=False)
    invoice = _sent(w, settings).invoice
    Vendor.objects.filter(pk=vendor.pk).update(active=True)
    with monkeypatch.context() as patch:
        sender = w["board"]
        patch.setattr(services, "own_interest", lambda u, _i: "Theirs" if u == sender else "")
        assert authorize.finish_waiting() == 0
        invoice.refresh_from_db()
        assert invoice.state == "pending_approval" and services.approvals_required(invoice) == 1
        assert authorize.shown(invoice) is None  # the page asks for an approval now
        services.approve(invoice, actor=w["board2"])  # with the page an approver needs
    invoice.refresh_from_db()
    assert invoice.state == "approved"


@pytest.mark.parametrize(
    ("on", "carries", "stands"), [(True, True, True), (False, True, False), (True, False, False)]
)
def test_an_automation_turned_off_since_authorizes_nothing(monkeypatch, on, carries, stands):
    monkeypatch.setattr(standing, "still", lambda pk: on)
    monkeypatch.setattr(authorize, "approval_carries", lambda *a: carries)
    row = SimpleNamespace(standing_id=1, standing=None, person=None, invoice=None)
    assert authorize._stands(row) is stands


@pytest.mark.usefixtures("fixed_day")
def test_a_difference_already_held_is_not_offered_for_another_reason_too(charges, monkeypatch):  # noqa: F811
    """#786: "Accept the difference" was shown and then refused."""
    uses.on(charges, charge=40_00, tolerance_cents=1_00)
    uses.sent(charges, 44_00)
    uses.line(charges, 44_64, uses.CHARGE)
    assert not uses.only().blocked
    held = SimpleNamespace(number="CHARGE-7")
    monkeypatch.setattr(use_charges, "_twice", lambda *a: held)
    row = uses.only()
    assert "Over the $40.00 limit" in row.why
    assert "CHARGE-7 already holds a difference" in row.blocked
