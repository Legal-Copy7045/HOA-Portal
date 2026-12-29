"""DocuPost as the second print-and-mail service (owner 2026-11-30): the board
picks PostGrid or DocuPost; DocuPost quotes the exact price before sending,
refuses a send its prepaid balance would not cover, reports each letter's
actual cost, which goes into the books (and, with the board's cited rule, on
the owner's account for a collection notice). Also the "Print and mail
service" page that compares the choices. A fake DocuPost replaces the
transport: nothing reaches the network. Synthetic data only."""

from __future__ import annotations

import json
import logging
import urllib.parse

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from comms import docupost, print_mail, print_mail_providers
from comms.models import (
    MailingEvent,
    ProviderMailing,
    ProviderPiece,
    ProviderPieceEvent,
    ProviderSettlement,
)
from comms.tests.test_print_mail import _case_copy, _rule
from comms.tests.test_print_mail import w as postgrid_w  # noqa: F401 - the shared fixture
from comms.tests.worker import run_sends
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.my_items import items_for
from ledger.models_collect import CollectionMailingCost
from operations.models import Invoice

pytestmark = pytest.mark.django_db
TOKEN = "dp" + "T0kEn" * 6  # fictional


class FakeDocuPost:
    def __init__(self):
        self.calls = []
        self.letters = {}  # id -> letter body
        self.by_key = {}
        self.unit = {"": 147, "certified": 1025, "certified_return_receipt": 1325}
        self.balance = 250.50
        self.fail_after = None
        self.n = 0

    def __call__(self, method, url, data, headers, timeout):
        parts = urllib.parse.urlsplit(url)
        path = parts.path.split("/v2/", 1)[1]
        query = dict(urllib.parse.parse_qsl(parts.query))
        self.calls.append(
            {"method": method, "url": url, "headers": headers, "data": data, "path": path}
        )
        if method == "GET" and path == "prices/letters":
            unit = self.unit[query.get("extra_service", "")] + 10 * (int(query["pages"]) - 1)
            qty = int(query.get("quantity", 1))
            return 200, json.dumps(
                {
                    "object": "price",
                    "type": "letter",
                    "currency": "usd",
                    "unit_price": unit / 100,
                    "quantity": qty,
                    "total": unit * qty / 100,
                    "estimated_delivery": "December 3rd to December 9th",
                    "options": {},
                }
            ).encode()
        if method == "GET" and path == "account":
            return 200, json.dumps(
                {"object": "account", "balance": self.balance, "currency": "usd"}
            ).encode()
        if method == "POST" and path == "letters":
            key = headers.get("Idempotency-Key")
            if key in self.by_key:
                return 200, json.dumps(self.letters[self.by_key[key]]).encode()
            if self.fail_after is not None and len(self.letters) >= self.fail_after:
                return 422, json.dumps(
                    {"error": {"code": "validation_failed", "message": "x"}, "request_id": "r"}
                ).encode()
            self.n += 1
            letter_id = f"letter_D{self.n:04d}"
            body = {"id": letter_id, "object": "letter", "status": "queued", "cost": None}
            self.letters[letter_id] = body
            self.by_key[key] = letter_id
            return 202, json.dumps(body).encode()
        if method == "GET" and path.startswith("letters/"):
            letter_id = path.split("/", 1)[1]
            if letter_id not in self.letters:
                return 404, json.dumps({"error": {"code": "not_found", "message": "x"}}).encode()
            return 200, json.dumps(self.letters[letter_id]).encode()
        if method == "POST" and path.endswith("/cancel"):
            letter_id = path.split("/")[1]
            self.letters[letter_id]["status"] = "canceled"
            return 200, json.dumps(self.letters[letter_id]).encode()
        return 404, b"{}"

    def accept_all(self, cost=1.47, sandbox=False):
        for body in self.letters.values():
            if body["status"] == "queued":
                body.update(
                    {
                        "status": "accepted",
                        "cost": cost,
                        "sandbox": sandbox,
                        "page_count": 1,
                        "delivery": {"status": "preparing", "tracking_number": None},
                    }
                )

    def sent(self):
        return [c for c in self.calls if c["method"] == "POST" and c["path"] == "letters"]


@pytest.fixture
def d(postgrid_w, settings, monkeypatch):  # noqa: F811
    w = postgrid_w
    settings.DOCUPOST_API_TOKEN = TOKEN
    fake = FakeDocuPost()
    monkeypatch.setattr(docupost, "transport", fake)
    community.set_rule(key="print_mail.provider", value="docupost", actor=w["board"])
    w["dp"] = fake
    return w


def _quoted(mailing, **kwargs):
    return print_mail.quote(mailing, **kwargs).total_cents


# --- The client ----------------------------------------------------------------------------


def test_token_goes_only_to_docupost_in_the_authorization_header(d):
    from core import credential_checks

    result = credential_checks.TESTERS["docupost"]()
    assert result.ok and "$250.50" in result.words
    (call,) = d["dp"].calls
    assert call["url"] == "https://api.docupost.com/v2/account"
    assert call["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert TOKEN not in call["url"]
    assert not docupost._allowed("https://evil.example/v2/letters")
    assert not docupost._allowed("http://api.docupost.com/v2/letters")


def test_dollars_become_whole_cents():
    assert docupost.cents(8.47) == 847 and docupost.cents("1.005") == 101
    assert docupost.cents(None) is None and docupost.cents(-1) is None
    assert docupost.cents(True) is None


def test_errors_are_short_codes_and_never_logged_with_the_token(d, caplog):
    d["dp"].fail_after = 0
    to = print_mail.sender_address()
    caplog.set_level(logging.DEBUG)
    with pytest.raises(docupost.DocuPostError) as exc:
        docupost.create_letter(
            to=to,
            sender=to,
            html="<p>x</p>",
            extra_service="",
            double_sided=False,
            idempotency_key="k" * 32,
            description="t",
        )
    assert exc.value.code == "rejected"
    assert TOKEN not in caplog.text and "Office Park" not in caplog.text


def _plain_letter(d):
    """A letter to owner A's home with nothing enclosed: what DocuPost, which
    prints from text only, can send (owner 2026-12-04: a delinquency notice
    carries its statement, so DocuPost refuses it)."""
    from comms import papermail

    mailing = papermail.create_mailing(
        actor=d["board"],
        defaults=papermail.source_defaults(),
        subject="Pool opening (test)",
        body="Dear {owner_names},\n\nThe pool opens soon.",
        everyone=True,
        lot_id=d["lot_a"].pk,
    )
    return None, None, mailing


# --- Choosing the service ----------------------------------------------------------------


def test_the_board_choice_picks_the_service(d):
    assert print_mail.provider() == "docupost"
    community.set_rule(key="print_mail.provider", value="postgrid", actor=d["board"])
    assert print_mail.provider() == "postgrid"
    community.set_rule(key="print_mail.provider", value="self", actor=d["board"])
    assert print_mail.provider() == "self"
    _case, _letter, mailing = _case_copy(d)
    with pytest.raises(print_mail.PrintMailError, match="print paper mail itself"):
        print_mail.send(mailing, actor=d["board"], category=d["postage"])


# --- Quote and send ------------------------------------------------------------------------


def test_the_quote_is_docupost_exact_price_and_sending_needs_it(d):
    _case, _letter, mailing = _plain_letter(d)
    quote = print_mail.quote(mailing)
    assert quote.total_cents == 147 and quote.balance_cents == 25050
    assert "December" in quote.estimated_delivery
    # A send without the price the person saw (or with an old one) is refused.
    with pytest.raises(print_mail.PrintMailError, match="look at it again"):
        print_mail.send(mailing, actor=d["board"], category=d["postage"], quoted_cents=100)
    assert d["dp"].sent() == []


def test_a_quote_above_the_balance_is_refused(d):
    d["dp"].balance = 1.00
    _case, _letter, mailing = _plain_letter(d)
    with pytest.raises(print_mail.PrintMailError, match="balance"):
        print_mail.send(
            mailing, actor=d["board"], category=d["postage"], quoted_cents=_quoted(mailing)
        )
    assert d["dp"].sent() == [] and not ProviderMailing.objects.unscoped("t").exists()


def test_send_queues_each_letter_once_as_html_with_its_own_idempotency_key(d):
    _case, _letter, mailing = _plain_letter(d)
    result = print_mail.send(
        mailing, actor=d["board"], category=d["postage"], quoted_cents=_quoted(mailing)
    )
    assert result.provider == "docupost" and result.live is None and result.pieces == 1
    (call,) = d["dp"].sent()
    body = json.loads(call["data"])
    assert set(body["document"]) == {"html"} and "<p>" in body["document"]["html"]
    assert body["to"]["address_line1"] == "1 Alpha Way" and body["to"]["state"] == "PA"
    assert call["headers"]["Idempotency-Key"]
    (piece,) = ProviderPiece.objects.unscoped("t").filter(provider_mailing=result.provider_mailing)
    assert piece.idempotency_key == call["headers"]["Idempotency-Key"]
    assert piece.cost_cents == 147  # the quote
    # Not marked, no invoice: that waits for DocuPost to accept.
    assert MailingEvent.objects.unscoped("t").filter(mailing=mailing).count() == 0
    assert not Invoice.objects.filter(vendor__name="DocuPost").exists()
    # A retry with the same key returns the first letter.
    to = print_mail.sender_address()
    kwargs = {
        "to": to,
        "sender": to,
        "html": "<p>x</p>",
        "extra_service": "",
        "double_sided": False,
        "idempotency_key": piece.idempotency_key,
        "description": "t",
    }
    assert docupost.create_letter(**kwargs).id == piece.order_id
    assert len(d["dp"].letters) == 1


def test_a_failure_part_way_cancels_what_was_queued_and_records_nothing(d):
    _case, _letter, mailing = _case_copy(d)
    community.set_rule(key="print_mail.provider", value="docupost", actor=d["board"])
    from comms import papermail

    mailing = papermail.create_mailing(
        actor=d["board"],
        defaults=papermail.source_defaults(),
        subject="Pool opening",
        body="Dear neighbors, the pool opens soon.",
        everyone=True,
    )
    d["dp"].fail_after = 1
    with pytest.raises(print_mail.PrintMailError, match=r"canceled\. Nothing was recorded"):
        print_mail.send(
            mailing, actor=d["board"], category=d["postage"], quoted_cents=_quoted(mailing)
        )
    assert all(b["status"] == "canceled" for b in d["dp"].letters.values())
    assert not ProviderMailing.objects.unscoped("t").filter(mailing=mailing).exists()


def test_a_service_mailing_cannot_be_marked_by_hand(d):
    from comms import papermail

    _case, _letter, mailing = _plain_letter(d)
    print_mail.send(mailing, actor=d["board"], category=d["postage"], quoted_cents=_quoted(mailing))
    from django.utils import timezone

    with pytest.raises(papermail.PaperMailError, match="print-and-mail service"):
        papermail.record_mailed(mailing, actor=d["board"], mailed_on=timezone.localdate())


# --- Polling and settling ------------------------------------------------------------------


def test_acceptance_records_the_actual_cost_once_and_the_invoice_uses_it(d):
    _case, _letter, mailing = _plain_letter(d)
    print_mail.send(mailing, actor=d["board"], category=d["postage"], quoted_cents=_quoted(mailing))
    print_mail.poll()  # still queued: nothing settled
    assert not ProviderSettlement.objects.unscoped("t").exists()
    d["dp"].accept_all(cost=1.52)
    first = print_mail.poll()
    again = print_mail.poll()
    assert first["settled"] == 1 and again["settled"] == 0 and again["new"] == 0
    settlement = ProviderSettlement.objects.unscoped("t").get()
    assert settlement.live_pieces == 1 and settlement.actual_cents == 152
    invoice = settlement.invoice
    assert invoice.vendor.name == "DocuPost" and invoice.amount_cents == 152
    assert invoice.category == d["postage"] and invoice.number == f"DP-{mailing.pk}"
    assert MailingEvent.objects.unscoped("t").get(mailing=mailing).kind == "mailed"
    costs = ProviderPieceEvent.objects.unscoped("t").filter(field="cost")
    assert [e.value for e in costs] == ["152"]
    ev = AuditEvent.objects.get(action="mailing.service_settled")
    assert ev.metadata["actual_cents"] == 152 and ev.metadata["invoice_id"] == invoice.pk
    with pytest.raises(AppendOnlyError):
        settlement.actual_cents = 1
        settlement.save()


def test_sandbox_letters_close_the_mailing_without_invoice(d):
    _case, _letter, mailing = _plain_letter(d)
    print_mail.send(mailing, actor=d["board"], category=d["postage"], quoted_cents=_quoted(mailing))
    d["dp"].accept_all(cost=1.47, sandbox=True)
    print_mail.poll()
    settlement = ProviderSettlement.objects.unscoped("t").get()
    assert settlement.sandbox_pieces == 1 and settlement.invoice is None
    assert MailingEvent.objects.unscoped("t").get(mailing=mailing).kind == "discarded"
    assert print_mail.test_mode("docupost") is True


def test_a_collection_notice_is_refused_because_its_statement_cannot_go(d, client):
    """Owner 2026-12-04: a delinquency notice says the statement is attached;
    DocuPost prints from text only, so it refuses the notice with a plain
    reason (the page says so before anyone tries) and nothing is sent or
    charged. Before, it mailed the letter without the statement."""
    _rule(d)
    _case, _letter, mailing = _case_copy(d)
    with pytest.raises(print_mail.PrintMailError, match="cannot print what goes with each letter"):
        print_mail.send(mailing, actor=d["board"], category=d["postage"], quoted_cents=147)
    assert d["dp"].sent() == [] and not ProviderMailing.objects.unscoped("t").exists()
    assert not CollectionMailingCost.objects.unscoped("t").exists()
    client.force_login(d["board"])
    page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert 'data-testid="print-mail-enclosure-refused"' in page
    assert "Get DocuPost's price" not in page


def test_a_statement_batch_is_refused_too(d):
    """The paper statement batch's covering letter says the statement is
    enclosed: DocuPost would have mailed the letter alone."""
    from django.utils import timezone

    from comms import paper_statements

    mailing = paper_statements.prepare_opening(
        community.paper_mail_groups(everyone=True),
        opening_on=timezone.localdate(),
        actor=d["board"],
    )
    with pytest.raises(print_mail.PrintMailError, match="cannot print what goes with each letter"):
        print_mail.send(mailing, actor=d["board"], category=d["postage"], quoted_cents=147)
    assert d["dp"].sent() == []


def test_a_failed_letter_is_a_my_item_until_seen(d):
    _case, _letter, mailing = _plain_letter(d)
    print_mail.send(mailing, actor=d["board"], category=d["postage"], quoted_cents=_quoted(mailing))
    for body in d["dp"].letters.values():
        body.update({"status": "failed", "error": {"code": "insufficient_funds", "message": "x"}})
    print_mail.poll()
    titles = [i.title for i in items_for(d["board"])]
    assert any("was not sent by DocuPost" in t for t in titles)
    settlement = ProviderSettlement.objects.unscoped("t").get()
    assert settlement.failed_pieces == 1 and settlement.invoice is None
    assert MailingEvent.objects.unscoped("t").filter(mailing=mailing).count() == 0
    piece = ProviderPiece.objects.unscoped("t").get()
    print_mail.mark_checked(piece, actor=d["board"])
    assert not any("was not sent by DocuPost" in i.title for i in items_for(d["board"]))


def test_low_balance_is_a_board_my_item(d):
    d["dp"].balance = 12.00
    print_mail.refresh_balance()
    assert any("DocuPost balance is $12.00" in i.title for i in items_for(d["board"]))
    assert not any("DocuPost balance" in i.title for i in items_for(d["manager"]))
    d["dp"].balance = 90.00
    print_mail.refresh_balance()
    assert not any("DocuPost balance" in i.title for i in items_for(d["board"]))


def test_switching_service_keeps_following_letters_already_sent(d):
    _case, _letter, mailing = _plain_letter(d)
    print_mail.send(mailing, actor=d["board"], category=d["postage"], quoted_cents=_quoted(mailing))
    community.set_rule(key="print_mail.provider", value="postgrid", actor=d["board"])
    d["dp"].accept_all()
    print_mail.poll()
    assert ProviderSettlement.objects.unscoped("t").count() == 1


# --- Pages ---------------------------------------------------------------------------------


def test_the_mailing_page_offers_the_quote_then_the_send(client, d):
    _case, _letter, mailing = _plain_letter(d)
    client.force_login(d["board"])
    url = reverse("paper_mail_detail", args=[mailing.pk])
    page = client.get(url).content.decode()
    assert "Send through the mail service (DocuPost)" in page and "Get DocuPost's price" in page
    assert 'data-testid="docupost-balance"' in page or "balance" in page
    page = client.get(url + "?quote=1&receipt=1").content.decode()
    assert 'data-testid="docupost-quote"' in page and "$1.47" in page
    response = client.post(
        reverse("paper_mail_send", args=[mailing.pk]),
        {"category": d["postage"].pk, "quoted_cents": "147"},
    )
    assert response.status_code == 302 and d["dp"].sent() == []  # queued, not sent inline
    run_sends(mailing)
    assert len(d["dp"].sent()) == 1


def test_owners_and_the_auditor_cannot_send(client, d):
    _case, _letter, mailing = _case_copy(d)
    auditor = make_member(roles=[Role.AUDITOR])
    for user in (d["owner_a"], auditor):
        client.force_login(user)
        response = client.post(
            reverse("paper_mail_send", args=[mailing.pk]),
            {"category": d["postage"].pk, "quoted_cents": "147"},
        )
        assert response.status_code in (403, 404)
    assert d["dp"].sent() == []


def test_choice_page_is_one_matrix_and_the_board_chooses(client, d):
    """Owner 2026-12-02: a real table, a column per option, a row per thing
    that matters, marks in words; the board chooses with one button per
    column (rule print_mail.provider, audited)."""
    client.force_login(d["board"])
    url = reverse("print_mail_choice")
    page = client.get(url).content.decode()
    assert "<h1>Print and mail service</h1>" in page
    assert page.count('<table class="pm-matrix" data-wide>') == 1  # phones get the cards
    assert '<th scope="col"' in page and '<th scope="row">' in page
    for c in print_mail_providers.CHOICES:
        assert f'data-testid="print-mail-choice-{c.key}"' in page  # column header
        assert f'data-testid="print-mail-card-{c.key}"' in page  # phone card
    for _key, label in print_mail_providers.ROWS:
        assert f'<th scope="row">{label}</th>' in page
    assert '<th scope="row">Set up on this portal</th>' in page
    assert '<th scope="row">Use this service</th>' in page
    # Marks carry words, not colour alone.
    assert '<strong class="pm-mark-words">Yes</strong>' in page
    assert '<strong class="pm-mark-words">No</strong>' in page
    # PostGrid's and Click2Mail's prices come from the board's price table.
    assert "Your price table: $1.06" in page and "Your price table: +$9.85" in page
    # The current choice is marked and has no button; the others have one.
    assert 'data-testid="print-mail-chosen-docupost"' in page
    assert 'data-testid="print-mail-use-docupost"' not in page
    assert 'value="click2mail"' in page and 'value="click2mail" disabled' not in page
    # The old prose cards and cost table are gone.
    assert "<h3>Pros</h3>" not in page and "print-mail-cost-table" not in page
    response = client.post(url, {"provider": "postgrid"})
    assert response.status_code == 302 and print_mail.provider() == "postgrid"
    assert AuditEvent.objects.filter(action="mailing.service_chosen").exists()
    client.post(url, {"provider": "nobody"})
    assert print_mail.provider() == "postgrid"


def test_set_up_states_and_the_recommendation_come_from_this_portal(client, d, settings):
    # DocuPost's token and PostGrid's test key are set (fixtures); Click2Mail is not.
    settings.CLICK2MAIL_USERNAME = ""
    client.force_login(d["board"])
    page = client.get(reverse("print_mail_choice")).content.decode()
    assert 'data-testid="print-mail-key-postgrid" data-state="test"' in page
    assert 'data-testid="print-mail-key-docupost" data-state="set"' in page
    assert 'data-testid="print-mail-key-click2mail" data-state="none"' in page
    assert "print-mail-keys-postgrid" not in page  # the board is not a sysadmin
    assert "print-mail-recommendation" not in page  # two are set up: nothing to say
    settings.DOCUPOST_API_TOKEN = ""  # nosec B105 - no token set
    page = client.get(reverse("print_mail_choice")).content.decode()
    assert "The current choice, DocuPost, is not set up yet" in page
    community.set_rule(key="print_mail.provider", value="self", actor=d["board"])
    page = client.get(reverse("print_mail_choice")).content.decode()
    assert "Only PostGrid is set up on this portal." in page


def test_a_sysadmin_on_the_board_gets_the_keys_link(client, d):
    both = make_member(board=True, roles=[Role.SYSADMIN])
    client.force_login(both)
    page = client.get(reverse("print_mail_choice")).content.decode()
    for key in ("postgrid", "docupost", "click2mail"):
        assert f'href="/ops/status/keys/{key}/"' in page
    assert "print-mail-keys-self" not in page


def test_manager_and_auditor_read_the_choice_page_but_cannot_save(client, d):
    auditor = make_member(roles=[Role.AUDITOR])
    for user in (d["manager"], auditor):
        client.force_login(user)
        page = client.get(reverse("print_mail_choice"))
        assert page.status_code == 200 and b'data-testid="print-mail-read-only"' in page.content
        response = client.post(reverse("print_mail_choice"), {"provider": "self"})
        assert response.status_code == 403
    assert print_mail.provider() == "docupost"


def test_owners_get_404_on_the_choice_page(client, d):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    assert client.get(reverse("print_mail_choice")).status_code == 404


def test_the_comparison_data_is_complete():
    rows = set(print_mail_providers.ROW_KEYS)
    marks = set(print_mail_providers.MARK_WORDS)
    for c in print_mail_providers.CHOICES:
        assert set(c.cells) == rows, c.key
        assert all(mark in marks and words for mark, words in c.cells.values()), c.key
    assert print_mail_providers.SELECTABLE == ("self", "postgrid", "docupost", "click2mail")
    assert print_mail_providers.LAST_REVIEWED == "2026-12-02"
    unset = print_mail_providers.matrix({})
    regular = next(r for r in unset if r["key"] == "regular")
    assert regular["cells"][1]["words"] == "Your price table: not set"


# --- The HTML letterhead (owner 2026-11-30) -------------------------------------------------


def test_letters_carry_an_html_letterhead_with_the_logo_and_name(d):
    _case, _letter, mailing = _case_copy(d)
    letters = print_mail.papermail._letters(mailing)
    html = print_mail.letter_html(mailing, letters[0])
    head = html.split("<hr", 1)[0]
    assert "<table" in head and "<svg" in head  # the default logo, inline
    assert "font-weight:bold" in head  # the association's name beside it
    assert "<?xml" not in html and "<script" not in html.lower()
    assert len(html) <= docupost.MAX_HTML


def test_a_logo_too_large_for_the_letter_is_left_out_and_the_name_stays(d, monkeypatch):
    from community import branding

    monkeypatch.setattr(branding, "logo_bytes", lambda: b"<svg>" + b"x" * 20000 + b"</svg>")
    _case, _letter, mailing = _case_copy(d)
    letters = print_mail.papermail._letters(mailing)
    html = print_mail.letter_html(mailing, letters[0])
    head = html.split("<hr", 1)[0]
    assert "<svg" not in head and "font-weight:bold" in head
    assert len(html) <= docupost.MAX_HTML


def test_the_html_letter_uses_the_pdfs_font(d):
    # Owner 2026-11-30: the same typeface as the portal's PDFs (Helvetica, black).
    _case, _letter, mailing = _case_copy(d)
    html = print_mail.letter_html(mailing, print_mail.papermail._letters(mailing)[0])
    assert "font-family:Helvetica,Arial,sans-serif;font-size:11pt;" in html
    assert "Georgia" not in html and "#1d4e3a" not in html


def test_the_test_box_sends_nothing_through_docupost(d, settings):
    # EXP-001 (0.55.0 full check).
    from core import environment

    settings.ENVIRONMENT = "test"
    _case, _letter, mailing = _case_copy(d)
    with pytest.raises(print_mail.PrintMailError, match="test system"):
        print_mail.send(mailing, actor=d["board"], category=d["postage"], quoted_cents=1)
    assert not d["dp"].sent()
    assert environment.DOCUPOST_REFUSED
