"""The print-and-mail service (D155): paper mail sent through PostGrid,
its cost entered as PostGrid's invoice, a collection notice's cost charged to
the owner where the board's cited rule allows it, status read by polling, a
returned letter on My items. A fake PostGrid replaces the transport: nothing
reaches the network. Synthetic data only."""

from __future__ import annotations

import json
import logging

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import papermail, postgrid, print_mail
from comms.models import (
    CaseLetterCopy,
    MailingEvent,
    ProviderMailing,
    ProviderPiece,
    ProviderPieceEvent,
)
from comms.services import paper_copy_of_case_letter
from comms.tests.worker import run_sends
from community import services as community
from community.models import CommunityProfile, Role
from community.tests.factories import LotFactory, make_member
from core import features, pdf_check
from core.append_only import AppendOnlyError
from core.my_items import items_for
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from ledger import collection_costs, services
from ledger.models import CollectionLetter, EntryKind, LedgerEntry, LetterKind
from ledger.models_collect import CollectionMailingCost
from operations import services as ops
from operations.models import Invoice

pytestmark = pytest.mark.django_db
TEST_KEY = "test_sk_" + "A1b2C3d4E5f6G7h8"  # fictional
LIVE_KEY = "live_sk_" + "Z9y8X7w6V5u4T3s2"  # fictional
CITE = "Declaration §6.5 and collection policy (demo)"
ADDRESS = "1 Alpha Way\nAnytown, PA 19380"


class FakePostGrid:
    def __init__(self, live=False):
        self.live = live
        self.calls = []
        self.orders = {}
        self.fail_letter_after = None
        self.status = {}
        self.contacts = {}
        self.records = {}  # what PostGrid writes down instead of what it was asked
        self.n = 0

    def __call__(self, method, url, data, headers, timeout):
        path = url.split("/print-mail/v1/", 1)[1]
        self.calls.append({"method": method, "url": url, "headers": headers, "data": data})
        if method == "POST" and path == "contacts":
            self.n += 1
            contact = {"id": f"contact_c{self.n:04d}", "object": "contact", **json.loads(data)}
            # As USPS writes it, which is no other address.
            for field in ("addressLine1", "addressLine2", "city"):
                if field in contact:
                    contact[field] = contact[field].upper().replace(" WAY", " WY")
            self.contacts[contact["id"]] = contact
            return 200, json.dumps(contact).encode()
        if method == "POST" and path == "letters":
            key = headers.get("Idempotency-Key")
            if key in self.orders:  # PostGrid answers a repeat with the first order
                return 200, json.dumps(self.orders[key]).encode()
            if b"top_first_page" in data:
                # PostGrid cancels a letter with anything where it prints the
                # addresses, also what can't be seen (owner 2026-12-23).
                start = data.index(b"Content-Type: application/pdf\r\n\r\n") + 33
                sent = data[start : data.rindex(b"\r\n--")]
                assert pdf_check.address_zone_empty(sent), "content in the address region"
            if self.fail_letter_after is not None and len(self.orders) >= self.fail_letter_after:
                return 422, json.dumps({"error": {"type": "invalid_request"}}).encode()
            self.n += 1
            to = data.split(b'name="to"\r\n\r\n', 1)[1].split(b"\r\n", 1)[0].decode()
            order = {
                "id": f"letter_L{self.n:04d}",
                "live": self.live,
                "status": "ready",
                "to": {**self.contacts[to], **self.records},
            }
            self.orders[key] = order
            return 200, json.dumps(order).encode()
        if method == "GET" and path.startswith("letters/"):
            order_id = path.split("/", 1)[1]
            body = {"id": order_id, "live": self.live, "status": "ready"}
            body.update(self.status.get(order_id, {}))
            return 200, json.dumps(body).encode()
        if method == "DELETE" and path.startswith("letters/"):
            order_id = path.split("/", 1)[1]
            return 200, json.dumps(
                {"id": order_id, "live": self.live, "status": "cancelled"}
            ).encode()
        if method == "GET" and path.startswith("letters?"):
            return 200, json.dumps({"data": [], "totalCount": 0, "live": self.live}).encode()
        return 404, b"{}"

    def letters(self):
        return [c for c in self.calls if c["method"] == "POST" and c["url"].endswith("/letters")]


@pytest.fixture
def w(settings, monkeypatch):
    settings.POSTGRID_API_KEY = TEST_KEY
    fake = FakePostGrid()
    monkeypatch.setattr(postgrid, "transport", fake)
    features.set_feature("print_mail_service", True, actor=SYSTEM)
    profile = CommunityProfile.get()
    profile.legal_name = "Example Farms HOA"
    profile.letterhead = "Example Farms HOA\n9 Office Park\nAnytown, PA 19380\ninfo@example.com"
    profile.save()
    board = make_member(board=True)
    board2 = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    lot_a = LotFactory(street_address=ADDRESS)
    lot_b = LotFactory(street_address="2 Beta Way\nAnytown, PA 19380")
    owner_a = make_member(lots=[lot_a], email="owner-a@example.test")
    owner_b = make_member(lots=[lot_b], email="owner-b@example.test")
    postage = ops.save_category(code="5350", name="Postage and printing", actor=board)
    return {
        "fake": fake,
        "board": board,
        "board2": board2,
        "manager": manager,
        "lot_a": lot_a,
        "lot_b": lot_b,
        "owner_a": owner_a,
        "owner_b": owner_b,
        "postage": postage,
    }


def _live(w, settings):
    settings.POSTGRID_API_KEY = LIVE_KEY
    w["fake"].live = True


def _case_copy(w, lot=None, kind=LetterKind.FIRST):
    lot = lot or w["lot_a"]
    services.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=20000,
        description="Assessment share (test)",
        actor=SYSTEM,  # free-form charges: the system or a charge-back (D146)
    )
    case = services.open_case(lot=lot, actor=w["board"])
    letter = CollectionLetter.objects.create(
        case=case, kind=kind, amount_cents=20000, generated_by=w["board"]
    )
    mailing = paper_copy_of_case_letter(letter, actor=w["board"])
    return case, letter, mailing


def _rule(w, value="true", citation=CITE):
    community.set_rule(
        key="collections.mailing_costs_chargeable", value=value, citation=citation, actor=w["board"]
    )


# --- The provider module ---------------------------------------------------------------


def test_addresses_are_read_as_us_addresses():
    a = postgrid.parse_address("Pat Example", ["1 Alpha Way", "Apt 2", "Anytown, PA 19380-1234"])
    assert (a.line1, a.line2, a.city, a.state, a.zip) == (
        "1 Alpha Way",
        "Apt 2",
        "Anytown",
        "PA",
        "19380-1234",
    )
    assert postgrid.parse_address("X", ["1 Alpha Way"]) is None
    one = postgrid.parse_address("X", ["1 Alpha Way, Anytown, pa. 19380"])
    assert (one.line1, one.city, one.state, one.zip) == ("1 Alpha Way", "Anytown", "PA", "19380")
    assert postgrid.parse_address("X", ["1 Alpha Way", "Somewhere far away"]) is None


def test_key_check_mails_nothing_and_sends_the_key_only_to_postgrid(w):
    from core import credential_checks

    result = credential_checks.TESTERS["postgrid"]()
    assert result.ok and "test" in result.words
    (call,) = w["fake"].calls
    assert call["method"] == "GET" and call["url"].startswith("https://api.postgrid.com/")
    assert call["headers"]["X-API-Key"] == TEST_KEY


def test_a_key_of_the_wrong_shape_is_refused(settings):
    settings.POSTGRID_API_KEY = "sk_something"
    cfg = postgrid.config()
    assert not cfg.configured and cfg.code == "bad_key"
    with pytest.raises(postgrid.PostGridError):
        postgrid.check_key()


def test_redirects_and_other_hosts_are_refused():
    assert not postgrid._allowed("https://evil.example/print-mail/v1/letters")
    assert not postgrid._allowed("http://api.postgrid.com/print-mail/v1/letters")
    assert postgrid._allowed("https://api.postgrid.com/print-mail/v1/letters")


def test_an_answer_in_the_other_mode_is_refused(w):
    w["fake"].live = True  # the key is a test key
    with pytest.raises(postgrid.PostGridError) as exc:
        postgrid.check_key()
    assert exc.value.code == "mode"


def test_the_same_idempotency_key_never_makes_a_second_letter(w):
    to = postgrid.parse_address("Pat", ["1 Alpha Way", "Anytown, PA 19380"])
    kwargs = {
        "to": to,
        "sender": to,
        "pdf_bytes": b"%PDF-1.4 test",
        "mailing_class": postgrid.FIRST_CLASS,
        "double_sided": False,
        "idempotency_key": "k" * 32,
        "description": "test",
        "metadata": {},
        "to_seen": True,  # not a PDF anybody could read
    }
    first = postgrid.create_letter(**kwargs)
    again = postgrid.create_letter(**kwargs)
    assert first.id == again.id and len(w["fake"].orders) == 1
    assert all(c["headers"]["Idempotency-Key"] == "k" * 32 for c in w["fake"].letters())


# --- Sending a mailing -----------------------------------------------------------------


def test_test_mode_sends_and_closes_the_mailing_without_invoice_or_charge(w):
    _rule(w)
    _case, _letter, mailing = _case_copy(w)
    result = print_mail.send(mailing, actor=w["board"], category=w["postage"])
    assert not result.live and result.invoice is None and result.charged_cents == 0
    # A first notice is not certified: one First-Class piece.
    (piece,) = ProviderPiece.objects.unscoped("t").filter(provider_mailing=result.provider_mailing)
    assert piece.copy == ProviderPiece.REGULAR and piece.mailing_class == "first_class"
    assert MailingEvent.objects.unscoped("t").get(mailing=mailing).kind == "discarded"
    assert not CollectionMailingCost.objects.unscoped("t").exists()
    assert not Invoice.objects.filter(vendor__name="PostGrid").exists()
    ev = AuditEvent.objects.get(action="mailing.service_sent")
    assert ev.metadata["live"] is False and ev.metadata["pieces"] == 1


def test_live_send_enters_the_invoice_and_charges_the_owner_with_the_rule(w, settings):
    _live(w, settings)
    _rule(w)
    _case, letter, mailing = _case_copy(w)
    before = services.balance(w["lot_a"].pk)
    result = print_mail.send(mailing, actor=w["manager"], category=w["postage"])
    assert result.live and result.pieces == 1
    invoice = result.invoice
    assert invoice.vendor.name == "PostGrid" and invoice.category == w["postage"]
    assert invoice.amount_cents == result.estimated_cents > 0
    # The manager sent it: a board member approves (a board member's own send does, by itself).
    assert invoice.state == "pending_approval"
    # The letter, with both addresses on it, and its statement page: $1.06 + $0.10.
    assert result.estimated_cents == 116
    cost = CollectionMailingCost.objects.unscoped("t").get(letter=letter)
    assert cost.amount_cents == 116 and cost.how == "service" and cost.citation == CITE
    # A collection cost (owner 2026-11-30), not an "other charge".
    assert cost.entry.kind == EntryKind.LEGAL_COST and CITE in cost.entry.description
    assert "Collection cost: mailing of first delinquency notice" in cost.entry.description
    assert services.balance(w["lot_a"].pk) == before + 116
    assert MailingEvent.objects.unscoped("t").get(mailing=mailing).kind == "mailed"
    ev = AuditEvent.objects.get(action="collections.mailing_cost_charged")
    assert ev.metadata["amount_cents"] == 116 and "owner" not in json.dumps(ev.metadata)


def test_without_the_rule_nothing_is_charged_and_the_reason_is_given(w, settings):
    _live(w, settings)
    _case, _letter, mailing = _case_copy(w)
    result = print_mail.send(mailing, actor=w["board"], category=w["postage"])
    assert result.charged_cents == 0 and "not charged" in result.charge_problem
    assert not CollectionMailingCost.objects.unscoped("t").exists()
    # A "yes" without its citation is not enough either.
    _rule(w, citation="")
    assert collection_costs.allowed()[0] is False


def test_a_final_notice_goes_certified_and_regular(w, settings):
    _live(w, settings)
    _, _, mailing = _case_copy(w, kind=LetterKind.FINAL)
    if not papermail.certified(mailing):
        pytest.skip("this community's final notice wording is not certified")
    result = print_mail.send(mailing, actor=w["board"], category=w["postage"])
    pieces = ProviderPiece.objects.unscoped("t").filter(provider_mailing=result.provider_mailing)
    assert sorted(p.mailing_class for p in pieces) == ["certified_return_receipt", "first_class"]
    # $1.16 regular + $1.16 + $9.85 certified with receipt.
    assert result.estimated_cents == 2 * 116 + 985  # 2 pages: letter, statement


def test_a_mailing_is_sent_once_and_cannot_also_be_marked_by_hand(w):
    _, _, mailing = _case_copy(w)
    print_mail.send(mailing, actor=w["board"], category=w["postage"])
    with pytest.raises(print_mail.PrintMailError):
        print_mail.send(mailing, actor=w["board"], category=w["postage"])
    with pytest.raises(papermail.PaperMailError):
        papermail.record_mailed(mailing, actor=w["board"], mailed_on=timezone.localdate())


def test_a_mailing_marked_mailed_by_hand_cannot_be_sent(w):
    _, _, mailing = _case_copy(w)
    papermail.record_mailed(mailing, actor=w["board"], mailed_on=timezone.localdate())
    with pytest.raises(print_mail.PrintMailError):
        print_mail.send(mailing, actor=w["board"], category=w["postage"])
    assert w["fake"].letters() == []


def test_a_failure_cancels_what_was_accepted_and_records_nothing(w):
    mailing = papermail.create_mailing(
        actor=w["board"],
        defaults=papermail.source_defaults(),
        subject="Pool opening",
        body="The pool opens Saturday.",
        everyone=True,
        lot_id=None,
    )
    w["fake"].fail_letter_after = 1
    with pytest.raises(print_mail.PrintMailError) as exc:
        print_mail.send(mailing, actor=w["board"], category=w["postage"])
    assert "canceled" in str(exc.value) and "Nothing was recorded" in str(exc.value)
    assert any(c["method"] == "DELETE" for c in w["fake"].calls)
    assert not ProviderMailing.objects.unscoped("t").exists()
    assert not MailingEvent.objects.unscoped("t").filter(mailing=mailing).exists()


def test_live_send_needs_an_expense_line(w, settings):
    _live(w, settings)
    _, _, mailing = _case_copy(w)
    with pytest.raises(print_mail.PrintMailError):
        print_mail.send(mailing, actor=w["board"], category=None)


def test_feature_off_and_no_key_refuse(w, settings):
    _, _, mailing = _case_copy(w)
    features.set_feature("print_mail_service", False, actor=SYSTEM)
    with pytest.raises(print_mail.PrintMailError):
        print_mail.send(mailing, actor=w["board"], category=w["postage"])
    features.set_feature("print_mail_service", True, actor=SYSTEM)
    settings.POSTGRID_API_KEY = ""
    with pytest.raises(print_mail.PrintMailError):
        print_mail.send(mailing, actor=w["board"], category=w["postage"])


def test_own_home_is_refused(w, settings):
    _live(w, settings)
    _rule(w)
    board_home = LotFactory(street_address="3 Gamma Way\nAnytown, PA 19380")
    own_board = make_member(board=True, lots=[board_home])
    _, _, mailing = _case_copy(w, lot=board_home)
    with pytest.raises(print_mail.PrintMailError):
        print_mail.send(mailing, actor=own_board, category=w["postage"])
    assert w["fake"].letters() == []


def test_no_key_name_or_address_in_logs(w, settings, caplog):
    _live(w, settings)
    _rule(w)
    caplog.set_level(logging.DEBUG)
    w["fake"].fail_letter_after = 0
    _, _, mailing = _case_copy(w)
    with pytest.raises(print_mail.PrintMailError):
        print_mail.send(mailing, actor=w["board"], category=w["postage"])
    text = caplog.text + json.dumps([r.__dict__.get("extra", "") for r in caplog.records])
    assert LIVE_KEY not in text and "Alpha Way" not in text and "Anytown" not in text


def test_records_are_append_only(w):
    _, _, mailing = _case_copy(w)
    result = print_mail.send(mailing, actor=w["board"], category=w["postage"])
    row = result.provider_mailing
    with pytest.raises(AppendOnlyError):
        row.save()
    with pytest.raises(AppendOnlyError):
        ProviderPiece.objects.unscoped("t").update(cost_cents=0)
    with pytest.raises(AppendOnlyError):
        CaseLetterCopy.objects.unscoped("t").all().delete()


# --- Status ----------------------------------------------------------------------------


def test_polling_stores_each_status_once_and_a_returned_letter_is_a_my_item(w):
    _, _, mailing = _case_copy(w)
    result = print_mail.send(mailing, actor=w["board"], category=w["postage"])
    (piece,) = ProviderPiece.objects.unscoped("t").filter(provider_mailing=result.provider_mailing)
    w["fake"].status[piece.order_id] = {
        "status": "processed_for_delivery",
        "imbStatus": "returned_to_sender",
    }
    first = print_mail.poll()
    again = print_mail.poll()
    assert first["new"] == 2 and again["new"] == 0
    with system_access("t"):
        values = list(ProviderPieceEvent.objects.filter(piece=piece).values_list("field", "value"))
    assert ("imb", "returned_to_sender") in values and values.count(("status", "ready")) == 1
    titles = [i.title for i in items_for(w["manager"])]
    assert any("was returned" in t for t in titles)
    print_mail.mark_checked(piece, actor=w["manager"])
    assert not any("was returned" in i.title for i in items_for(w["manager"]))
    # Completed letters are no longer read.
    w["fake"].status[piece.order_id] = {"status": "completed"}
    print_mail.poll()
    assert piece.pk not in {p.pk for p in print_mail.open_pieces()}


# --- Collection costs mailed by hand ---------------------------------------------------


def test_postage_for_a_notice_mailed_by_hand(w, client):
    _rule(w)
    case, letter, _mailing = _case_copy(w)
    client.force_login(w["manager"])
    url = reverse("collection_mailing_cost", args=[case.pk])
    response = client.post(url, {"letter": letter.pk, "amount": "0.73"})
    assert response.status_code == 302
    cost = CollectionMailingCost.objects.unscoped("t").get(letter=letter)
    assert cost.how == "by_hand" and cost.amount_cents == 73
    # Once per letter.
    client.post(url, {"letter": letter.pk, "amount": "0.73"})
    assert CollectionMailingCost.objects.unscoped("t").count() == 1
    with system_access("t"):
        assert LedgerEntry.objects.filter(pk=cost.entry_id, lot=w["lot_a"]).exists()


def test_postage_by_hand_needs_the_rule_and_a_sane_amount(w):
    _case, letter, _mailing = _case_copy(w)
    with pytest.raises(collection_costs.MailingCostError):
        collection_costs.charge(letter, 73, how="by_hand", actor=w["board"])
    _rule(w)
    with pytest.raises(collection_costs.MailingCostError):
        collection_costs.charge(letter, 50_000, how="by_hand", actor=w["board"])
    with pytest.raises(collection_costs.MailingCostError):
        collection_costs.charge(letter, 0, how="by_hand", actor=w["board"])


# --- Who may ---------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["owner_a", "owner_b"])
def test_owners_cannot_send_or_charge(w, client, who):
    _rule(w)
    case, letter, mailing = _case_copy(w)
    client.force_login(w[who])
    assert client.post(reverse("paper_mail_send", args=[mailing.pk])).status_code in (403, 404)
    response = client.post(
        reverse("collection_mailing_cost", args=[case.pk]), {"letter": letter.pk, "amount": "1"}
    )
    assert response.status_code in (403, 404)
    assert not ProviderMailing.objects.unscoped("t").exists()
    assert not CollectionMailingCost.objects.unscoped("t").exists()


def test_auditor_and_sysadmin_cannot_send(w, client):
    _, _, mailing = _case_copy(w)
    for user in (make_member(roles=[Role.AUDITOR]), make_member(roles=[Role.SYSADMIN])):
        client.force_login(user)
        assert client.post(reverse("paper_mail_send", args=[mailing.pk])).status_code in (
            403,
            404,
        )
    assert not ProviderMailing.objects.unscoped("t").exists()


def test_the_page_shows_the_send_form_then_the_status(w, client):
    _, _, mailing = _case_copy(w)
    client.force_login(w["board"])
    page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert 'data-testid="print-mail-service"' in page and "Test mode: nothing is mailed" in page
    assert "Send through PostGrid" in page and "5350 Postage and printing" in page
    response = client.post(
        reverse("paper_mail_send", args=[mailing.pk]), {"category": w["postage"].pk}
    )
    assert response.status_code == 302
    page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert 'data-testid="service-send"' in page and "Send through PostGrid" not in page
    run_sends(mailing)
    page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert 'data-testid="print-mail-pieces"' in page and "Send through PostGrid" not in page


def test_without_expense_lines_the_page_says_where_to_add_one(w, client, monkeypatch):
    """Owner 2026-12-23, a new portal: "I don't have an expense line to pick"."""
    _, _, mailing = _case_copy(w)
    ops.update_category(w["postage"], name=w["postage"].name, active=False, actor=w["board"])
    client.force_login(w["board"])
    page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert "Send through PostGrid" in page and "pm-category" not in page  # test mode
    monkeypatch.setattr(print_mail, "test_mode", lambda which=None: False)
    chart = reverse("chart_of_accounts")
    for user, link in ((w["board"], True), (w["manager"], False)):
        client.force_login(user)
        page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
        note = page.split('data-testid="no-expense-lines"', 1)[1].split("</div>", 1)[0]
        assert (f'href="{chart}"' in note) is link, user
        assert ("Ask a board member" in note) is not link
        assert "pm-category" not in page and "Send through PostGrid" not in page
    # The page it links to needs both rights (#537).
    from core import policy

    real = policy.can
    for right in ("books.manage", "budget.manage"):
        with monkeypatch.context() as without:
            without.setattr(
                policy,
                "can",
                lambda user, action, right=right: action != right and real(user, action),
            )
            client.force_login(w["board"])
            page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
        note = page.split('data-testid="no-expense-lines"', 1)[1].split("</div>", 1)[0]
        assert "Ask a board member" in note and f'href="{chart}"' not in note


def test_feature_off_hides_the_section_and_404s_the_actions(w, client):
    _, _, mailing = _case_copy(w)
    features.set_feature("print_mail_service", False, actor=SYSTEM)
    client.force_login(w["board"])
    page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert "print-mail-service" not in page
    assert client.post(reverse("paper_mail_send", args=[mailing.pk])).status_code == 404


def test_the_test_box_refuses_live_mail(w, settings):
    # EXP-001 (0.55.0 full check): the test box never mails a real letter.
    from comms import postgrid
    from core import credential_checks, environment

    settings.ENVIRONMENT = "test"
    settings.POSTGRID_API_KEY = LIVE_KEY
    cfg = postgrid.config()
    assert not cfg.configured and cfg.problem == environment.LIVE_MAIL_REFUSED
    values = {"POSTGRID_API_KEY": LIVE_KEY}
    problems = credential_checks.validate("postgrid", values, merged=values)
    assert environment.LIVE_MAIL_REFUSED in problems
    settings.POSTGRID_API_KEY = TEST_KEY
    assert postgrid.config().configured


# --- Enclosures (owner 2026-12-04, "Enclosures by letter") ------------------------------


def test_a_delinquency_notice_copy_carries_its_statement_on_every_path(w):
    """The notice says "please review the attached statement of your
    account": its paper copy printed from Paper mail and the piece the
    service prints both carry the statement after the letter. Before, both
    were the letter alone."""
    _case, _letter, mailing = _case_copy(w)
    letter = papermail.letters(mailing)[0]
    for data in (
        papermail.one_letter_pdf(mailing, letter)[0],
        papermail.letters_pdf(mailing, duplex=False)[0],
    ):
        text = pdf_text(data)
        assert "attached statement" in text  # the letter
        # New charges only: the activity alone lists them (catch-up #343).
        assert "Account activity" in text and "Assessment share (test)" in text


@pytest.mark.parametrize(
    ("path", "answers", "look"),
    [
        ("letters", [(200, b"cut off")], True),  # taken, but nothing here has its number
        ("letters", [(503, b"{}"), (422, b"{}")], True),  # no answer first, then refused
        ("letters", [(429, b"{}"), (422, b"{}")], False),  # refused both times
        ("contacts", [(503, b"{}"), (422, b"{}")], False),  # no letter was asked for yet
    ],
)
def test_a_letter_postgrid_may_have_taken_is_said_and_no_other(w, monkeypatch, path, answers, look):
    """Stand-in SIR-563 and SIR-564: "Nothing was recorded" alone invites a second letter."""
    mailing = papermail.create_mailing(
        actor=w["board"],
        defaults=papermail.source_defaults(),
        subject="Pool opening",
        body="The pool opens Saturday.",
        everyone=True,
        lot_id=None,
    )
    real, left = postgrid.transport, list(answers)

    def transport(method, url, *args, **kwargs):
        if method == "POST" and url.endswith("/" + path) and left:
            return left.pop(0)
        return real(method, url, *args, **kwargs)

    monkeypatch.setattr(postgrid, "transport", transport)
    with pytest.raises(print_mail.PrintMailError) as exc:
        print_mail.send(mailing, actor=w["board"], category=w["postage"])
    assert ("look at PostGrid's dashboard" in str(exc.value)) is look
    assert left == [] and not ProviderMailing.objects.unscoped("t").exists()


REFUSED_ADDRESS = {"type": "address_error", "message": "Address 9 Faraway Road failed"}
# As PostGrid answered the first real letter (the address is made up).
CANT_SEND_FROM = {
    "type": "address_strictness_error",
    "message": "You cannot send from 'C/O 9 FARAWAY ROAD' because it failed to verify with "
    "error(s): ['generic: Incorrect Value: PO Box/Bag identifier']. Your address strictness "
    "setting only allows sending from addresses we are able to verify or correct.",
}
CANT_SEND_TO = CANT_SEND_FROM | {
    "message": CANT_SEND_FROM["message"].replace("send from", "send to")
}


@pytest.mark.parametrize(
    ("failed", "refused", "error", "says", "never"),
    [
        # A letter to an address the postal database doesn't have.
        ("to", "letters", REFUSED_ADDRESS, "no match for it", "return"),
        ("from", "letters", REFUSED_ADDRESS, "the association's return address", "goes to"),
        ("both", "letters", REFUSED_ADDRESS, "did not say which", "no match"),
        # Its own words say which side, whatever the contacts said.
        ("", "letters", CANT_SEND_FROM, "return address: check it on Letters and", "goes to"),
        ("", "letters", CANT_SEND_TO, "this letter goes to: check it", "return address"),
        # PostGrid would not take the contact itself.
        ("to", "to", REFUSED_ADDRESS, "the address this letter goes to", "no match"),
        ("from", "from", REFUSED_ADDRESS, "the association's return address", "no match"),
        # Another reason that only mentions a contact or an email address.
        (
            "",
            "letters",
            {"type": "x_error", "message": "Contact support"},
            "refused the letter",
            "",
        ),
        ("", "letters", {"type": "Main St 9", "message": "Email address?"}, "the letter (see", ""),
    ],
)
def test_the_refused_address_is_named_and_never_shown(
    w, monkeypatch, caplog, failed, refused, error, says, never
):
    """Owner 2026-12-23: the first real letter was refused with "could not use an address"."""
    mailing = papermail.create_mailing(
        actor=w["board"],
        defaults=papermail.source_defaults(),
        subject="Pool opening",
        body="The pool opens Saturday.",
        everyone=True,
        lot_id=None,
    )
    real, contacts = postgrid.transport, []

    def transport(method, url, *args, **kwargs):
        here = "letters"
        if url.endswith("/contacts"):
            contacts.append(url)
            here = "to" if len(contacts) == 1 else "from"
        if here == refused:
            return 422, json.dumps({"error": error}).encode()
        status, raw = real(method, url, *args, **kwargs)
        if here != "letters":
            bad = failed in (here, "both")
            raw = json.dumps(
                json.loads(raw) | {"addressStatus": "failed" if bad else "verified"}
            ).encode()
        return status, raw

    monkeypatch.setattr(postgrid, "transport", transport)
    with pytest.raises(print_mail.PrintMailError) as exc:
        print_mail.send(mailing, actor=w["board"], category=w["postage"])
    words = str(exc.value)
    assert says in words and (not never or never not in words)
    kind = error["type"] if error["type"].endswith("_error") else ""
    assert ("name for the error: " + kind in words) is bool(kind)
    shown = words + "".join(str(vars(r)) for r in caplog.records if r.name == "comms.postgrid")
    assert "Faraway" not in shown and "Main St" not in shown


def test_a_care_of_line_without_a_name_is_stopped_before_it_is_sent(w, client):
    """PostGrid refuses "C/O 12 Main St"; with a name it is sent as a name, not a street."""
    profile = CommunityProfile.get()
    for line, problem in (
        ("C/O 9 Office Park", True),
        ("c/o: 9 Office Park", True),
        ("C/O\n9 Office Park", True),
        ("C/O PO Box 9", True),
        ("C/O 1st Choice Management\n9 Office Park", False),
        ("C/O 3 Rivers Management\n9 Office Park", False),
        ("C/O 3 Rivers Management\nRR 2 Box 5", False),  # a street line too (#537)
        ("C/O 3 Rivers Management\nRural Route 2 Box 5", False),
        ("C/O 3 Rivers Management\nHC 67 Box 9", False),
        ("C/O RR 2 Box 5", True),
        ("C/O Dana Example\n9 Office Park", False),
        ("9 Office Park", False),
    ):
        profile.letterhead = f"Example Farms HOA\n{line}\nAnytown, PA 19380"
        profile.save()
        assert bool(print_mail.return_problem()) is problem, line
        client.force_login(w["board"])
        page = client.get(reverse("letters_settings")).content.decode()
        assert ("return-address-problem" in page) is problem, line

    named = postgrid.parse_address(
        "Example Farms HOA",
        ["C/O Dana Example", "9 Office Park", "Anytown, PA 19380"],
        company=True,
    )
    body = postgrid._contact_body(named)
    assert body["addressLine1"] == "9 Office Park" and "addressLine2" not in body
    kept = postgrid.parse_address(
        "Dana", ["C/O Lee Example, 9 Office Park", "Suite 4", "Anytown, PA 19380"]
    )
    assert postgrid._contact_body(kept)["addressLine2"] == "Suite 4"  # its street stays
    assert body["companyName"] == "Example Farms HOA" and body["firstName"] == "C/O Dana Example"
