"""Click2Mail as the third print-and-mail service (0.60.0): the board can
choose it on Print and mail service; letters go through the same Paper mail
send as PostGrid's (cost estimated from the price rules, entered as
Click2Mail's invoice when live, a collection notice's cost charged with the
board's cited rule), statuses and USPS tracking are read back by polling, and
its login is entered only on Keys and connections. Staging mails nothing;
production is refused on a test system. A fake Click2Mail replaces the
transport: nothing reaches the network. Synthetic data only."""

from __future__ import annotations

import base64
import json
import logging
import time
import urllib.parse

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from comms import click2mail, papermail, postgrid, print_mail, print_mail_providers
from comms.models import MailingEvent, ProviderMailing, ProviderPiece, ProviderPieceEvent
from comms.tests.test_print_mail import CITE, _case_copy, _rule
from comms.tests.test_print_mail import w as postgrid_w  # noqa: F401 - the shared fixture
from comms.tests.worker import run_sends
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import credential_checks, credentials, environment
from core.models import CredentialChange
from core.my_items import items_for
from core.scoping import system_access
from ledger import services
from ledger.models import LetterKind
from ledger.models_collect import CollectionMailingCost
from operations.models import Invoice

pytestmark = pytest.mark.django_db
USERNAME = "portal-test@example.test"  # fictional
PASSWORD = "TESTONLY-c2m-" + "password-1"  # nosec B105 - fictional test value
CHECK = {"check": "keys-confirmed"}

OK_ = "<status>0</status><description>Success</description>"


class FakeClick2Mail:
    """Click2Mail's REST API as far as the portal uses it, in XML."""

    def __init__(self):
        self.calls = []
        self.n = 1000
        self.jobs: dict[str, dict] = {}
        self.fail_job_after = None  # refuse job creation once this many exist
        self.fail_submit_after = None  # a server error on submit after this many
        self.server_errors = {}  # path start -> count of 503 answers first
        self.credit = "125.40"

    def __call__(self, method, url, data, headers, timeout):
        parts = urllib.parse.urlsplit(url)
        path = parts.path.split("/molpro/", 1)[1]
        query = dict(urllib.parse.parse_qsl(parts.query))
        self.calls.append(
            {
                "method": method,
                "url": url,
                "host": parts.hostname,
                "path": path,
                "query": query,
                "headers": headers,
                "data": data,
            }
        )
        for start, left in self.server_errors.items():
            if left and path.startswith(start):
                self.server_errors[start] = left - 1
                return 503, b""
        if method == "GET" and path == "account/credit":
            return 200, (
                f"<credit><allowNegative>false</allowNegative><balance>{self.credit}"
                "</balance></credit>"
            ).encode()
        if method == "POST" and path == "documents":
            self.n += 1
            return 200, f"<document><id>{self.n}</id>{OK_}</document>".encode()
        if method == "POST" and path == "addressLists":
            self.n += 1
            return 200, (
                f"<addressList><id>{self.n}</id><status>3</status>"
                "<description>Address list created</description></addressList>"
            ).encode()
        if method == "POST" and path == "jobs":
            if self.fail_job_after is not None and len(self.jobs) >= self.fail_job_after:
                return 200, (
                    b"<job><status>9</status><description>Invalid address list</description></job>"
                )
            self.n += 1
            job_id = str(self.n)
            fields = dict(urllib.parse.parse_qsl(data.decode()))
            self.jobs[job_id] = {"words": "EDITING", "fields": fields, "tracking": []}
            return 200, f"<job><id>{job_id}</id>{OK_}</job>".encode()
        if method == "POST" and path.endswith("/submit"):
            job_id = path.split("/")[1]
            submitted = sum(1 for j in self.jobs.values() if j["words"] != "EDITING")
            if self.fail_submit_after is not None and submitted >= self.fail_submit_after:
                return 503, b""
            self.jobs[job_id]["words"] = "SUBMITTED"
            self.jobs[job_id]["billing"] = dict(urllib.parse.parse_qsl(data.decode()))
            return 200, f"<job><id>{job_id}</id>{OK_}</job>".encode()
        if method == "POST" and path.endswith("/cancel"):
            job_id = path.split("/")[1]
            self.jobs[job_id]["words"] = "CANCELLED"
            return 200, f"<job><id>{job_id}</id>{OK_}</job>".encode()
        if method == "GET" and path.endswith("/tracking"):
            job_id = path.split("/")[1]
            items = "".join(
                f"<tracking_item><barCode>{code}</barCode><status>{words}</status>"
                "<dateTime>2026-12-02 10:00:00</dateTime></tracking_item>"
                for code, words in self.jobs[job_id]["tracking"]
            )
            return 200, (
                f"<tracking><job_id>{job_id}</job_id><tracking_items>{items}</tracking_items>"
                "</tracking>"
            ).encode()
        if method == "GET" and path.startswith("jobs/"):
            job_id = path.split("/")[1]
            if job_id not in self.jobs:
                return 404, b"<job><status>1</status><description>Not found</description></job>"
            return 200, (
                f"<job><id>{job_id}</id><status>0</status>"
                f"<description>{self.jobs[job_id]['words']}</description></job>"
            ).encode()
        return 404, b""

    def submitted(self):
        return [c for c in self.calls if c["path"].endswith("/submit")]

    def made_jobs(self):
        return [c for c in self.calls if c["method"] == "POST" and c["path"] == "jobs"]


@pytest.fixture
def c(postgrid_w, settings, monkeypatch):  # noqa: F811
    w = postgrid_w
    settings.CLICK2MAIL_ENVIRONMENT = "staging"
    settings.CLICK2MAIL_USERNAME = USERNAME
    settings.CLICK2MAIL_PASSWORD = PASSWORD
    fake = FakeClick2Mail()
    monkeypatch.setattr(click2mail, "transport", fake)
    community.set_rule(key="print_mail.provider", value="click2mail", actor=w["board"])
    w["c2m"] = fake
    return w


def _production(settings):
    settings.CLICK2MAIL_ENVIRONMENT = "production"


def _sender():
    return postgrid.parse_address(
        "Example Farms HOA", ["9 Office Park", "Anytown, PA 19380"], company=True
    )


def _to(name="Pat & Lee <Example>"):
    return postgrid.parse_address(name, ["1 Alpha Way", "Apt 2", "Anytown, PA 19380"])


def _letter(**kwargs):
    defaults = {
        "to": _to(),
        "sender": _sender(),
        "pdf_bytes": b"%PDF-1.4 test",
        "mailing_class": click2mail.FIRST_CLASS,
        "double_sided": False,
        "reference": "portal-test",
    }
    defaults.update(kwargs)
    return click2mail.create_letter(**defaults)


# --- The client: hosts, login and request building -----------------------------------------


def test_login_goes_only_to_the_staging_host_by_default_and_the_check_mails_nothing(c):
    result = credential_checks.TESTERS["click2mail"]()
    assert result.ok and "staging: nothing is mailed" in result.words and "$125.40" in result.words
    (call,) = c["c2m"].calls
    assert call["method"] == "GET" and call["path"] == "account/credit"
    assert call["url"].startswith("https://stage-rest.click2mail.com/molpro/")
    expected = base64.b64encode(f"{USERNAME}:{PASSWORD}".encode()).decode()
    assert call["headers"]["Authorization"] == f"Basic {expected}"
    assert click2mail.test_mode() and print_mail.test_mode() is True


def test_production_is_its_own_host_and_is_live(c, settings):
    _production(settings)
    cfg = click2mail.config()
    assert cfg.live and cfg.host == "rest.click2mail.com"
    click2mail.check_key()
    assert c["c2m"].calls[-1]["url"].startswith("https://rest.click2mail.com/molpro/")
    assert not click2mail.test_mode()


def test_redirects_and_other_hosts_are_refused():
    host = "stage-rest.click2mail.com"
    assert click2mail._allowed(f"https://{host}/molpro/jobs", host)
    assert not click2mail._allowed(f"http://{host}/molpro/jobs", host)
    assert not click2mail._allowed("https://evil.example/molpro/jobs", "evil.example")
    assert not click2mail._allowed(f"https://{host}:8443/molpro/jobs", host)
    assert not click2mail._allowed(f"https://{host}/other/jobs", host)


def test_a_letter_is_document_address_list_job_and_submit(c):
    order = _letter()
    paths = [(call["method"], call["path"]) for call in c["c2m"].calls]
    assert paths == [
        ("POST", "documents"),
        ("POST", "addressLists"),
        ("POST", "jobs"),
        ("POST", f"jobs/{order.id}/submit"),
    ]
    document, address_list, _job, submit = c["c2m"].calls
    assert document["headers"]["Content-Type"].startswith("multipart/form-data; boundary=")
    assert b'name="documentClass"\r\n\r\nLetter 8.5 x 11' in document["data"]
    assert b'name="documentFormat"\r\n\r\nPDF' in document["data"]
    assert b"%PDF-1.4 test" in document["data"]
    # The address list is XML with every value escaped.
    assert address_list["headers"]["Content-Type"] == "application/xml"
    body = address_list["data"].decode()
    assert "<Lastname>Pat &amp; Lee &lt;Example&gt;</Lastname>" in body
    assert "<Address1>1 Alpha Way</Address1><Address2>Apt 2</Address2>" in body
    assert "<City>Anytown</City><State>PA</State><Postalcode>19380</Postalcode>" in body
    fields = c["c2m"].jobs[order.id]["fields"]
    assert fields["envelope"] == "#10 Double Window"
    assert fields["layout"] == "Address on Separate Page"
    assert fields["mailClass"] == "First Class"
    assert fields["color"] == "Black and White" and fields["printOption"] == "Printing One side"
    assert fields["rtnName"] == "Example Farms HOA" and fields["rtnZip"] == "19380"
    assert fields["documentId"] and fields["addressId"]
    assert c["c2m"].jobs[order.id]["billing"] == {"billingType": "User Credit"}
    assert submit["headers"]["Content-Type"] == "application/x-www-form-urlencoded"
    assert order.status == click2mail.SUBMITTED and order.live is False


@pytest.mark.parametrize(
    ("mailing_class", "words"),
    [
        (click2mail.FIRST_CLASS, "First Class"),
        (click2mail.CERTIFIED, "Certified Mail"),
        (click2mail.CERTIFIED_RECEIPT, "Certified Mail with Electronic Return Receipt"),
    ],
)
def test_certified_and_regular_mail_classes(c, mailing_class, words):
    order = _letter(mailing_class=mailing_class, double_sided=True)
    fields = c["c2m"].jobs[order.id]["fields"]
    assert fields["mailClass"] == words and fields["printOption"] == "Printing both sides"


def test_an_unknown_mailing_class_is_refused_before_any_call(c):
    with pytest.raises(ValueError):
        _letter(mailing_class="priority")
    assert c["c2m"].calls == []


# --- Status mapping -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("words", "status"),
    [
        ("EDITING", click2mail.CREATED),
        ("Submitted", click2mail.SUBMITTED),
        ("Pending Payment", click2mail.SUBMITTED),
        ("In Production", click2mail.PRINTING),
        ("Printing", click2mail.PRINTING),
        ("Mailed", click2mail.MAILED),
        ("Completed", click2mail.MAILED),
        ("Cancelled", click2mail.CANCELLED),  # us-english: keep (Click2Mail's own word)
        ("Canceled", click2mail.CANCELLED),
        ("Something new", ""),
    ],
)
def test_job_status_words(words, status):
    assert click2mail.job_status(words) == status


@pytest.mark.parametrize(
    ("words", "status"),
    [
        ("Accepted at USPS Origin Facility", click2mail.ENTERED),
        ("In Transit", click2mail.ENTERED),
        ("Out for Delivery", click2mail.OUT_FOR_DELIVERY),
        ("Delivered", click2mail.DELIVERED),
        ("Returned to Sender", click2mail.RETURNED),
        ("Undeliverable as Addressed", click2mail.RETURNED),
        ("", ""),
    ],
)
def test_scan_words(words, status):
    assert click2mail.scan_status(words) == status


def test_status_words_cover_every_status():
    for status in (*click2mail.STATUSES, *click2mail.IMB_STATUSES):
        assert click2mail.STATUS_WORDS[status]
    assert click2mail.RETURNED == postgrid.RETURNED  # one My item for a returned letter


def test_dollars_become_whole_cents():
    assert click2mail.cents("12.345") == 1235
    assert click2mail.cents("$1,000.10") == 100010
    assert click2mail.cents("") is None and click2mail.cents("n/a") is None


# --- Errors ---------------------------------------------------------------------------------


def test_errors_are_short_codes(c, monkeypatch):
    for status, body, code in [
        (401, b"", "auth"),
        (403, b"<error>no</error>", "auth"),
        (429, b"", "rate_limited"),
        (500, b"", "server"),
        (400, b"<job><status>2</status><description>Bad zip</description></job>", "address"),
        (400, b"<job><description>Not enough credit</description></job>", "credit"),
        (400, b"<job><description>Nope</description></job>", "rejected"),
        (200, b"not xml at all", "protocol"),
        (
            200,
            b"<job><status>9</status><description>Invalid address</description></job>",
            "address",
        ),
    ]:
        monkeypatch.setattr(click2mail, "transport", lambda *a, s=status, b=body: (s, b))
        with pytest.raises(click2mail.Click2MailError) as exc:
            click2mail.create_job({"documentId": "1"})
        assert exc.value.code == code, (status, body)
    monkeypatch.setattr(click2mail, "transport", lambda *a: (200, b"<job><id>no-number</id></job>"))
    with pytest.raises(click2mail.Click2MailError) as exc:
        click2mail.create_job({})
    assert exc.value.code == "protocol"


def test_an_entity_laden_answer_is_not_parsed(monkeypatch, c):
    bomb = (
        b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaaaaaaaa">]>'
        b"<credit><balance>&a;</balance></credit>"
    )
    monkeypatch.setattr(click2mail, "transport", lambda *a: (200, bomb))
    with pytest.raises(click2mail.Click2MailError) as exc:
        click2mail.check_key()
    assert exc.value.code == "protocol"


def test_a_network_failure_is_a_short_code(c, monkeypatch):
    def down(*a):
        raise OSError("unreachable")

    monkeypatch.setattr(click2mail, "transport", down)
    with pytest.raises(click2mail.Click2MailError) as exc:
        click2mail.check_key()
    assert exc.value.code == "network" and exc.value.transient


def test_steps_that_mail_nothing_are_retried_once_but_submit_never(c):
    c["c2m"].server_errors = {"documents": 1, "addressLists": 1, "jobs": 0}
    order = _letter()
    assert sum(1 for x in c["c2m"].calls if x["path"] == "documents") == 2
    assert sum(1 for x in c["c2m"].calls if x["path"] == "addressLists") == 2
    assert order.id in c["c2m"].jobs
    c["c2m"].fail_submit_after = 1
    with pytest.raises(click2mail.Click2MailError) as exc:
        _letter()
    assert exc.value.code == "server" and exc.value.job_id  # the caller cancels it
    assert len(c["c2m"].submitted()) == 2  # one each: the failed submit is not repeated


def test_not_configured_and_bad_user_names(settings):
    settings.CLICK2MAIL_USERNAME = ""
    settings.CLICK2MAIL_PASSWORD = ""  # nosec B105 - no password set
    assert click2mail.config().code == "not_configured"
    settings.CLICK2MAIL_USERNAME = "has spaces in it"
    settings.CLICK2MAIL_PASSWORD = PASSWORD
    cfg = click2mail.config()
    assert not cfg.configured and cfg.code == "bad_key"
    assert PASSWORD not in repr(cfg)
    values = {"CLICK2MAIL_USERNAME": "has spaces in it"}
    problems = credential_checks.validate("click2mail", values, merged=values)
    assert any("Click2Mail user name" in p for p in problems)


# --- Sending a mailing through the Paper mail flow ----------------------------------------------


def test_the_board_choice_picks_click2mail(c):
    assert print_mail.provider() == print_mail.CLICK2MAIL
    assert print_mail.provider_name() == "Click2Mail"
    assert print_mail.configured() == (True, "")
    assert print_mail.active()


def test_staging_sends_and_closes_the_mailing_without_invoice_or_charge(c):
    _rule(c)
    _case, _letter_row, mailing = _case_copy(c)
    result = print_mail.send(mailing, actor=c["board"], category=c["postage"])
    assert result.provider == "click2mail" and not result.live and result.invoice is None
    assert result.charged_cents == 0
    row = result.provider_mailing
    assert row.provider == "click2mail" and row.live is False
    (piece,) = ProviderPiece.objects.unscoped("t").filter(provider_mailing=row)
    assert piece.copy == ProviderPiece.REGULAR and piece.mailing_class == "first_class"
    assert piece.order_id in c["c2m"].jobs
    assert MailingEvent.objects.unscoped("t").get(mailing=mailing).kind == "discarded"
    assert not CollectionMailingCost.objects.unscoped("t").exists()
    assert not Invoice.objects.filter(vendor__name="Click2Mail").exists()
    ev = AuditEvent.objects.get(action="mailing.service_sent")
    assert ev.metadata["provider"] == "click2mail" and ev.metadata["live"] is False
    assert all(c_["host"] == "stage-rest.click2mail.com" for c_ in c["c2m"].calls)


def test_production_enters_click2mails_invoice_and_charges_the_owner_with_the_rule(c, settings):
    _production(settings)
    _rule(c)
    _case, letter, mailing = _case_copy(c)
    before = services.balance(c["lot_a"].pk)
    result = print_mail.send(mailing, actor=c["manager"], category=c["postage"])
    assert result.live and result.pieces == 1 and result.estimated_cents == 116 + 10  # 2 pages
    invoice = result.invoice
    assert invoice.vendor.name == "Click2Mail" and invoice.number == f"C2M-{mailing.pk}"
    assert (
        invoice.amount_cents == 126 and invoice.state == "pending_approval"
    )  # the manager sent it
    assert "Click2Mail's statement" in invoice.description
    cost = CollectionMailingCost.objects.unscoped("t").get(letter=letter)
    assert cost.amount_cents == 126 and cost.how == "service" and cost.citation == CITE
    assert services.balance(c["lot_a"].pk) == before + 126
    assert MailingEvent.objects.unscoped("t").get(mailing=mailing).kind == "mailed"
    assert all(c_["host"] == "rest.click2mail.com" for c_ in c["c2m"].calls)


def test_production_needs_an_expense_line(c, settings):
    _production(settings)
    _, _, mailing = _case_copy(c)
    with pytest.raises(print_mail.PrintMailError):
        print_mail.send(mailing, actor=c["board"], category=None)
    assert c["c2m"].calls == []


def test_a_final_notice_goes_certified_with_receipt_and_regular(c, settings):
    _production(settings)
    _, _, mailing = _case_copy(c, kind=LetterKind.FINAL)
    if not papermail.certified(mailing):
        pytest.skip("this community's final notice wording is not certified")
    result = print_mail.send(mailing, actor=c["board"], category=c["postage"])
    pieces = ProviderPiece.objects.unscoped("t").filter(provider_mailing=result.provider_mailing)
    assert sorted(p.mailing_class for p in pieces) == ["certified_return_receipt", "first_class"]
    words = sorted(j["fields"]["mailClass"] for j in c["c2m"].jobs.values())
    assert words == ["Certified Mail with Electronic Return Receipt", "First Class"]
    assert result.estimated_cents == 2 * (116 + 10) + 985  # 2 pages: letter, statement


def test_a_final_notice_without_the_receipt_goes_plain_certified(c, settings):
    _, _, mailing = _case_copy(c, kind=LetterKind.FINAL)
    if not papermail.certified(mailing):
        pytest.skip("this community's final notice wording is not certified")
    print_mail.send(mailing, actor=c["board"], category=c["postage"], receipt=False)
    words = sorted(j["fields"]["mailClass"] for j in c["c2m"].jobs.values())
    assert words == ["Certified Mail", "First Class"]


def _everyone(c):
    return papermail.create_mailing(
        actor=c["board"],
        defaults=papermail.source_defaults(),
        subject="Pool opening",
        body="The pool opens Saturday.",
        everyone=True,
        lot_id=None,
    )


def test_a_failure_cancels_what_was_submitted_and_records_nothing(c):
    mailing = _everyone(c)
    c["c2m"].fail_job_after = 1
    with pytest.raises(print_mail.PrintMailError) as exc:
        print_mail.send(mailing, actor=c["board"], category=c["postage"])
    assert "canceled" in str(exc.value) and "Nothing was recorded" in str(exc.value)
    assert "address" in str(exc.value)
    assert any(x["path"].endswith("/cancel") for x in c["c2m"].calls)
    assert not ProviderMailing.objects.unscoped("t").exists()
    assert not MailingEvent.objects.unscoped("t").filter(mailing=mailing).exists()


def test_a_failed_submit_cancels_that_job_too(c):
    mailing = _everyone(c)
    c["c2m"].fail_submit_after = 1
    with pytest.raises(print_mail.PrintMailError) as exc:
        print_mail.send(mailing, actor=c["board"], category=c["postage"])
    assert "2 of 2 letter(s) already with Click2Mail were canceled" in str(exc.value)
    assert all(j["words"] == "CANCELLED" for j in c["c2m"].jobs.values())
    assert not ProviderMailing.objects.unscoped("t").exists()


def test_a_mailing_is_sent_once_and_cannot_also_be_marked_by_hand(c):
    _, _, mailing = _case_copy(c)
    print_mail.send(mailing, actor=c["board"], category=c["postage"])
    with pytest.raises(print_mail.PrintMailError):
        print_mail.send(mailing, actor=c["board"], category=c["postage"])
    with pytest.raises(papermail.PaperMailError):
        papermail.record_mailed(mailing, actor=c["board"], discard=True)


def test_own_home_is_refused(c, settings):
    _production(settings)
    _rule(c)
    board_home = LotFactory(street_address="3 Gamma Way\nAnytown, PA 19380")
    own_board = make_member(board=True, lots=[board_home])
    _, _, mailing = _case_copy(c, lot=board_home)
    with pytest.raises(print_mail.PrintMailError):
        print_mail.send(mailing, actor=own_board, category=c["postage"])
    assert c["c2m"].calls == []


def test_no_login_name_or_address_in_logs(c, settings, caplog):
    _production(settings)
    caplog.set_level(logging.DEBUG)
    c["c2m"].fail_job_after = 0
    _, _, mailing = _case_copy(c)
    with pytest.raises(print_mail.PrintMailError):
        print_mail.send(mailing, actor=c["board"], category=c["postage"])
    text = caplog.text + json.dumps([str(r.__dict__) for r in caplog.records])
    assert "click2mail.request_failed" in text
    for secret in (PASSWORD, USERNAME, "Alpha Way", "Anytown"):
        assert secret not in text


# --- Status and tracking ---------------------------------------------------------------------


def test_polling_stores_status_and_tracking_once_and_a_returned_letter_is_a_my_item(c):
    _, _, mailing = _case_copy(c)
    result = print_mail.send(mailing, actor=c["board"], category=c["postage"])
    (piece,) = ProviderPiece.objects.unscoped("t").filter(provider_mailing=result.provider_mailing)
    job = c["c2m"].jobs[piece.order_id]
    job["words"] = "Mailed"
    job["tracking"] = [("0027012345", "In Transit"), ("0027012345", "Returned to Sender")]
    first = print_mail.poll()
    again = print_mail.poll()
    assert first["new"] == 2 and again["new"] == 0 and first["failure"] == ""
    with system_access("t"):
        values = list(ProviderPieceEvent.objects.filter(piece=piece).values_list("field", "value"))
    assert ("status", "mailed") in values and ("imb", "returned_to_sender") in values
    titles = [i.title for i in items_for(c["manager"])]
    assert any("sent through Click2Mail was returned" in t for t in titles)
    (row,) = print_mail.piece_rows(result.provider_mailing)
    assert row["returned"] and row["words"] == "Returned to the association"
    print_mail.mark_checked(piece, actor=c["manager"])
    assert not any("was returned" in i.title for i in items_for(c["manager"]))


def test_a_delivered_certified_letter_shows_its_tracking_number_and_is_no_longer_read(c, settings):
    _, _, mailing = _case_copy(c, kind=LetterKind.FINAL)
    if not papermail.certified(mailing):
        pytest.skip("this community's final notice wording is not certified")
    result = print_mail.send(mailing, actor=c["board"], category=c["postage"])
    pieces = ProviderPiece.objects.unscoped("t").filter(provider_mailing=result.provider_mailing)
    certified = next(p for p in pieces if p.copy == ProviderPiece.CERTIFIED)
    job = c["c2m"].jobs[certified.order_id]
    job["words"] = "Mailed"
    job["tracking"] = [("9407111899223197428490", "Delivered")]
    print_mail.poll()
    tracking_calls = [x for x in c["c2m"].calls if x["path"].endswith("/tracking")]
    assert {"trackingType": "Certified"} in [x["query"] for x in tracking_calls]
    rows = {r["piece"].pk: r for r in print_mail.piece_rows(result.provider_mailing)}
    assert rows[certified.pk]["tracking"] == "9407111899223197428490"
    assert rows[certified.pk]["words"] == "Delivered"
    assert certified.pk not in {p.pk for p in print_mail.open_pieces()}


def test_a_wrong_login_stops_polling_click2mail_and_is_reported(c, monkeypatch):
    _, _, mailing = _case_copy(c)
    print_mail.send(mailing, actor=c["board"], category=c["postage"])
    monkeypatch.setattr(click2mail, "transport", lambda *a: (401, b""))
    out = print_mail.poll()
    assert out["failure"] == "auth" and out["checked"] == 0
    summary = print_mail.status_summary()
    assert summary["provider"] == "Click2Mail" and "Click2Mail refused" in summary["last_failure"]


def test_switching_service_keeps_following_click2mail_letters(c):
    _, _, mailing = _case_copy(c)
    result = print_mail.send(mailing, actor=c["board"], category=c["postage"])
    community.set_rule(key="print_mail.provider", value="postgrid", actor=c["board"])
    (piece,) = ProviderPiece.objects.unscoped("t").filter(provider_mailing=result.provider_mailing)
    c["c2m"].jobs[piece.order_id]["words"] = "In Production"
    print_mail.poll()
    with system_access("t"):
        assert ProviderPieceEvent.objects.filter(piece=piece, value="printing").exists()


# --- The test system and Keys and connections ------------------------------------------------


def test_a_test_system_refuses_production(c, settings):
    settings.ENVIRONMENT = "test"
    _production(settings)
    cfg = click2mail.config()
    assert not cfg.configured and cfg.problem == environment.CLICK2MAIL_LIVE_REFUSED
    values = {"CLICK2MAIL_ENVIRONMENT": "production"}
    problems = credential_checks.validate("click2mail", values, merged=values)
    assert environment.CLICK2MAIL_LIVE_REFUSED in problems
    _, _, mailing = _case_copy(c)
    with pytest.raises(print_mail.PrintMailError):
        print_mail.send(mailing, actor=c["board"], category=c["postage"])
    assert c["c2m"].calls == []
    # Staging stays usable there.
    settings.CLICK2MAIL_ENVIRONMENT = "staging"
    assert click2mail.config().configured
    assert not credential_checks.validate(
        "click2mail", {"CLICK2MAIL_ENVIRONMENT": "staging"}, merged={}
    )


def test_the_login_follows_postgrids_key_rules():
    service = credentials.BY_KEY["click2mail"]
    postgrid_service = credentials.BY_KEY["postgrid"]
    assert service.approval == postgrid_service.approval is True
    assert service.feature == postgrid_service.feature == "print_mail_service"
    assert service.field("CLICK2MAIL_PASSWORD").secret
    assert not service.audit_values  # never a value in the audit or the board's notice
    # Changing the site or the user name means typing the password again.
    assert set(service.endpoint) == {"CLICK2MAIL_ENVIRONMENT", "CLICK2MAIL_USERNAME"}


def test_a_new_site_needs_the_password_typed_again(settings):
    settings.CLICK2MAIL_USERNAME = USERNAME
    settings.CLICK2MAIL_PASSWORD = PASSWORD
    retype = credentials.secrets_to_retype("click2mail", {"CLICK2MAIL_ENVIRONMENT": "production"})
    assert retype == ["Click2Mail password"]
    assert not credentials.secrets_to_retype(
        "click2mail",
        {"CLICK2MAIL_ENVIRONMENT": "production", "CLICK2MAIL_PASSWORD": "x"},  # nosec B105
    )


def _mfa(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


def _form(action="save", **extra):
    return {
        **CHECK,
        "action": action,
        "CLICK2MAIL_ENVIRONMENT": "staging",
        "CLICK2MAIL_USERNAME": USERNAME,
        "CLICK2MAIL_PASSWORD": PASSWORD,
        "confirm": "on",
        **extra,
    }


@pytest.mark.parametrize("who", ["owner_a", "board", "manager", "auditor"])
def test_only_sysadmins_save_test_or_remove_the_login(c, client, who):
    user = make_member(roles=[Role.AUDITOR]) if who == "auditor" else c[who]
    _mfa(client, user)  # even with a fresh second factor
    url = reverse("keys_service", args=["click2mail"])
    assert client.get(url).status_code == 403
    for action in ("test", "save", "clear"):
        assert client.post(url, _form(action)).status_code == 403
    assert not CredentialChange.objects.exists()
    assert c["c2m"].calls == []
    with pytest.raises(Exception, match=r"system\.manage_keys"):
        credentials.save(user, "click2mail", {"CLICK2MAIL_USERNAME": USERNAME})
    with pytest.raises(Exception, match=r"system\.manage_keys"):
        credentials.clear(user, "click2mail")


def test_a_sysadmin_needs_a_fresh_second_factor(c, client):
    admin = make_member(roles=[Role.SYSADMIN])
    client.force_login(admin)
    url = reverse("keys_service", args=["click2mail"])
    for response in (client.get(url), client.post(url, _form())):
        assert response.status_code == 302
        assert response["Location"].startswith(reverse("mfa_reauthenticate"))
    assert not CredentialChange.objects.exists()


def test_a_sysadmin_tests_then_saves_and_only_names_are_audited(c, client, settings):
    settings.CLICK2MAIL_USERNAME = ""
    settings.CLICK2MAIL_PASSWORD = ""  # nosec B105 - no password set
    admin = make_member(roles=[Role.SYSADMIN])
    _mfa(client, admin)
    url = reverse("keys_service", args=["click2mail"])
    page = client.post(url, _form("test")).content.decode()
    assert "Test passed" in page and not CredentialChange.objects.exists()
    assert c["c2m"].calls[-1]["path"] == "account/credit"  # the harmless read
    assert client.post(url, _form()).status_code == 302
    change = CredentialChange.objects.get()
    assert change.service == "click2mail" and change.test_ok is True
    saved = AuditEvent.objects.get(action="system.credential_saved")
    assert saved.metadata["service"] == "click2mail"
    assert "CLICK2MAIL_PASSWORD" in saved.metadata["names"]
    dumped = json.dumps(list(AuditEvent.objects.values_list("metadata", flat=True)))
    assert PASSWORD not in dumped and USERNAME not in dumped


def test_a_failed_login_test_refuses_the_save(c, client, settings, monkeypatch):
    settings.CLICK2MAIL_USERNAME = ""
    settings.CLICK2MAIL_PASSWORD = ""  # nosec B105 - no password set
    monkeypatch.setattr(click2mail, "transport", lambda *a: (401, b""))
    admin = make_member(roles=[Role.SYSADMIN])
    _mfa(client, admin)
    page = client.post(reverse("keys_service", args=["click2mail"]), _form()).content.decode()
    assert "Test failed" in page and "Click2Mail refused" in page
    assert not CredentialChange.objects.exists()


def test_provider_health_lists_click2mail():
    from core import provider_checks

    provider = provider_checks.BY_KEY["click2mail"]
    assert provider.label == "Print and mail (Click2Mail)"


# --- The choice page and who may ------------------------------------------------------------------


def test_choice_page_offers_click2mail_and_the_board_chooses_it(client, c):
    community.set_rule(key="print_mail.provider", value="postgrid", actor=c["board"])
    client.force_login(c["board"])
    url = reverse("print_mail_choice")
    page = client.get(url).content.decode()
    assert 'data-testid="print-mail-choice-click2mail"' in page
    assert 'data-testid="print-mail-use-click2mail"' in page
    assert 'data-testid="print-mail-key-click2mail" data-state="test"' in page
    assert "A separate staging site that never mails" in page
    assert "User name and password" in page
    response = client.post(url, {"provider": "click2mail"})
    assert response.status_code == 302 and print_mail.provider() == "click2mail"
    ev = AuditEvent.objects.filter(action="mailing.service_chosen").latest("id")
    assert ev.metadata == {"provider": "click2mail"}
    page = client.get(url).content.decode()
    assert 'data-testid="print-mail-chosen-click2mail"' in page


def test_click2mail_production_shows_as_live(client, c, settings):
    _production(settings)
    client.force_login(c["board"])
    page = client.get(reverse("print_mail_choice")).content.decode()
    assert 'data-testid="print-mail-key-click2mail" data-state="live"' in page


def test_the_comparison_is_honest_about_click2mail():
    choice = print_mail_providers.BY_KEY["click2mail"]
    assert choice.selectable and choice.credential == "click2mail" and choice.estimated
    assert "Estimate" in choice.cells["costs"][1]
    assert choice.cells["login"][1] == "User name and password"
    assert "click2mail" in print_mail_providers.SELECTABLE


def test_the_mailing_page_shows_staging_and_the_send_form(client, c):
    _, _, mailing = _case_copy(c)
    client.force_login(c["board"])
    page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert "Send through the mail service (Click2Mail)" in page
    assert "Test mode (Click2Mail&#x27;s staging site)" in page or (
        "Test mode (Click2Mail's staging site)" in page
    )
    assert 'data-testid="click2mail-about"' in page and "Send through Click2Mail" in page
    client.post(reverse("paper_mail_send", args=[mailing.pk]), {"category": c["postage"].pk})
    run_sends(mailing)
    page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert "staging site accepted 1 piece(s)" in page
    assert 'data-testid="print-mail-pieces"' in page and "Sent to Click2Mail in test mode" in page


@pytest.mark.parametrize("who", ["owner_a", "owner_b"])
def test_owners_cannot_send_see_the_choice_or_another_owners_mailing(client, c, who):
    _rule(c)
    _, _, mailing = _case_copy(c)  # about owner A's home
    client.force_login(c[who])
    assert client.post(reverse("paper_mail_send", args=[mailing.pk])).status_code in (403, 404)
    assert client.get(reverse("paper_mail_detail", args=[mailing.pk])).status_code in (403, 404)
    assert client.get(reverse("print_mail_choice")).status_code == 404
    assert client.post(reverse("print_mail_choice"), {"provider": "self"}).status_code == 404
    assert c["c2m"].calls == [] and print_mail.provider() == "click2mail"
    assert not ProviderMailing.objects.unscoped("t").exists()


def test_auditor_and_sysadmin_cannot_send(client, c):
    _, _, mailing = _case_copy(c)
    for user in (make_member(roles=[Role.AUDITOR]), make_member(roles=[Role.SYSADMIN])):
        client.force_login(user)
        assert client.post(reverse("paper_mail_send", args=[mailing.pk])).status_code in (403, 404)
    assert c["c2m"].calls == []
