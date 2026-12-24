"""Outside service costs (D-SERVICE-COSTS, owner 2026-12-22): what each outside service costs by
month, every figure saying where it comes from. Fake providers replace the transport: nothing
reaches the network, and nothing here enters an invoice or the books."""

from __future__ import annotations

import datetime
import json
import urllib.error
from urllib.parse import parse_qs, urlsplit

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms.models import OutgoingEmail
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import credential_checks, credentials, service_bills, sysadmin
from core import service_costs as costs
from core.models import AIUsage, ServiceBill, ServiceBillRead, ServicePrice
from core.scoping import system_access

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
FIXED_DAY = datetime.date(2026, 12, 22)

URL = "/ops/costs/"
SID, OTHER_SID = "AC" + "1" * 32, "AC" + "2" * 32
AUTH = "TESTONLY" + "t" * 24  # nosec B105 - fictional
SES_KEY = "AKIA" + "TESTONLY00000000"  # nosec B105 - fictional
SES_SECRET = "TESTONLY" + "s" * 32  # nosec B105 - fictional
CF_ACCOUNT = "ab12" * 8
CF_TOKEN = "TESTONLY" + "c" * 32  # nosec B105 - fictional
NOW = datetime.datetime(2026, 12, 22, 15, 0, tzinfo=datetime.UTC)
DEC, NOV, OCT = (datetime.date(2026, m, 1) for m in (12, 11, 10))


@pytest.fixture
def admin():
    return make_member(roles=[Role.SYSADMIN])


@pytest.fixture
def board():
    return make_member(board=True, lots=[LotFactory()])


@pytest.fixture
def twilio(settings):
    settings.SMS_ACCOUNT_SID, settings.SMS_AUTH_TOKEN = SID, AUTH


@pytest.fixture
def amazon(settings):
    settings.SES_REGION = "us-east-2"
    settings.SES_ACCESS_KEY_ID, settings.SES_SECRET_ACCESS_KEY = SES_KEY, SES_SECRET
    settings.SES_CONFIGURATION_SET = "portal-events"
    settings.SES_QUEUE_URL = "https://sqs.us-east-2.amazonaws.com/000000000000/reports"


@pytest.fixture
def cloudflare(settings):
    settings.CLOUDFLARE_BILLING_ACCOUNT_ID = CF_ACCOUNT
    settings.CLOUDFLARE_BILLING_TOKEN = CF_TOKEN


class Fake:
    """Answers like Twilio, Cost Explorer and Cloudflare; keeps every call."""

    def __init__(self):
        self.calls = []
        self.answer = {}  # host -> (status, body) or an exception
        self.twilio = {"totalprice": {NOV: "3.10", DEC: "1.25"}, "sms": {NOV: "2.00", DEC: "0.25"}}
        self.amazon = [
            (NOV, False, {"Amazon Simple Email Service": "0.32", "Tax": "0.02"}),
            (DEC, True, {"Amazon Simple Email Service": "0.10", "Credits": "-0.04"}),
        ]
        self.cloudflare = [("2026-12-08", "R2 Storage", 0.45), ("2026-11-08", "R2 Storage", 0.3)]

    def __call__(self, method, url, body, headers):
        parts = urlsplit(url)
        self.calls.append({"method": method, "url": url, "body": body, "headers": headers})
        planned = self.answer.get(parts.hostname)
        if isinstance(planned, Exception):
            raise planned
        if planned:
            return planned[0], json.dumps(planned[1]).encode()
        query = parse_qs(parts.query)
        if parts.hostname == "api.twilio.com":
            category = query["Category"][0]
            rows = [
                {"category": category, "price": p, "price_unit": "usd", "start_date": str(m)}
                for m, p in self.twilio.get(category, {}).items()
            ]
            return 200, json.dumps({"usage_records": rows}).encode()
        if parts.hostname == "ce.us-east-1.amazonaws.com":
            results = [
                {
                    "TimePeriod": {"Start": str(m), "End": str(m)},
                    "Estimated": estimated,
                    "Groups": [
                        {"Keys": [n], "Metrics": {"UnblendedCost": {"Amount": a, "Unit": "USD"}}}
                        for n, a in groups.items()
                    ],
                }
                for m, estimated, groups in self.amazon
            ]
            return 200, json.dumps({"ResultsByTime": results}).encode()
        lines = [
            {
                "BillingPeriodStart": f"{start}T00:00:00Z",
                "BillingCurrency": "USD",
                "BilledCost": cost,
                "ServiceName": name,
            }
            for start, name, cost in self.cloudflare
            if self.in_range(start, query)
        ]
        return 200, json.dumps({"success": True, "result": lines}).encode()

    @staticmethod
    def in_range(start, query):
        """No dates: the period under way. Dates: the periods they touch, whole."""
        if "from" not in query:
            return start == "2026-12-08"
        ends = str(service_bills._on_a_month(datetime.date.fromisoformat(start)))
        return start <= query["to"][0] and ends > query["from"][0]

    def hosts(self):
        return [urlsplit(c["url"]).hostname for c in self.calls]


@pytest.fixture
def fake(monkeypatch):
    found = Fake()
    monkeypatch.setattr(service_bills, "transport", found)
    return found


def bill(service, month):
    return ServiceBill.objects.get(service=service, month=month)


def emails(count, at, provider="ses"):
    with system_access("t"):
        return OutgoingEmail.objects.create(
            ref=f"cost-{provider}-{at.timestamp()}", provider=provider, mail_kind="notice",
            recipients=count, sent_at=at,
        )  # fmt: skip


def row(key, listed=None):
    found = [r for r in costs.rows(listed or costs.months()) if r.key == key]
    return found[0] if found else None


# --- Reading the bills --------------------------------------------------------------------


def test_twilio_keeps_each_months_total_and_its_parts(twilio, fake):
    assert service_bills.read_all(NOW) == {"twilio": "ok"}
    november = bill("twilio", NOV)
    assert november.amount_micros == 3_100_000 and november.final
    assert november.lines == [["Text messages", 2_000_000], ["Other", 1_100_000]]
    assert not bill("twilio", DEC).final  # still growing
    read = ServiceBillRead.objects.get(service="twilio")
    assert read.ok_at == NOW and read.code == ""
    assert set(fake.hosts()) == {"api.twilio.com"}
    assert all("IncludeSubaccounts=false" in c["url"] for c in fake.calls)


def test_one_twilio_account_on_both_entries_is_counted_once(twilio, fake, settings):
    settings.TWILIO_VERIFY_ACCOUNT_SID, settings.TWILIO_VERIFY_AUTH_TOKEN = SID, AUTH
    service_bills.read_all(NOW)
    assert bill("twilio", DEC).amount_micros == 1_250_000
    settings.TWILIO_VERIFY_ACCOUNT_SID = OTHER_SID
    service_bills.read_all(NOW)
    assert bill("twilio", DEC).amount_micros == 2_500_000


def test_twilio_parts_that_overlap_show_only_the_total(twilio, fake):
    fake.twilio["sms"][NOV] = "9.00"
    service_bills.read_all(NOW)
    assert bill("twilio", NOV).lines == [] and bill("twilio", NOV).amount_micros == 3_100_000


def test_amazon_asks_cost_explorer_once_with_a_signed_request(amazon, fake):
    assert service_bills.read_all(NOW) == {"amazon": "ok"}
    (call,) = fake.calls
    assert call["url"] == "https://ce.us-east-1.amazonaws.com/" and call["method"] == "POST"
    assert call["headers"]["X-Amz-Target"] == "AWSInsightsIndexService.GetCostAndUsage"
    assert "/us-east-1/ce/aws4_request" in call["headers"]["Authorization"]
    assert SES_SECRET not in json.dumps(call["headers"])
    period = json.loads(call["body"])["TimePeriod"]
    assert period == {"Start": "2026-07-01", "End": "2026-12-22"}
    assert bill("amazon", NOV).amount_micros == 340_000 and bill("amazon", NOV).final
    assert bill("amazon", DEC).amount_micros == 60_000 and not bill("amazon", DEC).final


def test_amazon_is_never_charged_twice_in_a_day(amazon, fake):
    service_bills.read_all(NOW)
    assert service_bills.read_all(NOW + datetime.timedelta(hours=23)) == {"amazon": "skipped"}
    assert len(fake.calls) == 1
    assert service_bills.read_all(NOW + datetime.timedelta(hours=25)) == {"amazon": "ok"}


def test_a_refused_amazon_read_can_be_tried_again_after_ten_minutes(amazon, fake):
    fake.answer["ce.us-east-1.amazonaws.com"] = (400, {"__type": "AccessDeniedException"})
    assert service_bills.read_all(NOW) == {"amazon": "refused"}
    assert service_bills.read_all(NOW + datetime.timedelta(minutes=5)) == {"amazon": "skipped"}
    del fake.answer["ce.us-east-1.amazonaws.com"]
    assert service_bills.read_all(NOW + datetime.timedelta(minutes=11)) == {"amazon": "ok"}


def test_amazon_pages_stop_at_the_limit(amazon, fake):
    fake.answer["ce.us-east-1.amazonaws.com"] = (200, {"ResultsByTime": [], "NextPageToken": "x"})
    assert service_bills.read_all(NOW) == {"amazon": "protocol"}
    assert len(fake.calls) == service_bills.MAX_PAGES
    assert not ServiceBill.objects.exists()


def test_cloudflare_reads_this_billing_period_and_the_one_before(cloudflare, fake):
    assert service_bills.read_all(NOW) == {"cloudflare": "ok"}
    first, second = fake.calls
    assert "from=" not in first["url"]
    assert second["url"].endswith("?from=2026-11-08&to=2026-12-07")
    assert first["headers"]["Authorization"] == f"Bearer {CF_TOKEN}"
    assert bill("cloudflare", DEC).amount_micros == 450_000 and not bill("cloudflare", DEC).final
    assert bill("cloudflare", NOV).amount_micros == 300_000 and bill("cloudflare", NOV).final


def test_cloudflare_with_no_paid_use_is_zero(cloudflare, fake):
    fake.cloudflare = []
    service_bills.read_all(NOW)
    assert bill("cloudflare", DEC).amount_micros == 0
    fake.answer["api.cloudflare.com"] = (200, {"success": True})  # no result at all
    later = NOW + datetime.timedelta(days=8)
    assert service_bills.read_all(later) == {"cloudflare": "protocol"}


def test_a_period_just_ended_is_read_to_its_end_when_the_new_one_has_no_lines(cloudflare, fake):
    fake.cloudflare = [("2026-11-08", "R2 Storage", 0.7)]
    service_bills.read_all(datetime.datetime(2026, 12, 14, 15, tzinfo=datetime.UTC))
    assert bill("cloudflare", NOV).amount_micros == 700_000 and bill("cloudflare", NOV).final
    assert bill("cloudflare", DEC).amount_micros == 0 and not bill("cloudflare", DEC).final
    assert fake.calls[-1]["url"].endswith("?from=2026-11-08&to=2026-12-07")


def test_a_bill_whose_charges_stopped_early_still_becomes_final(cloudflare, monkeypatch):
    """Charges only in a period's first days, and none since."""
    asked = []

    def answer(method, url, body, headers):
        query = parse_qs(urlsplit(url).query)
        lines = []
        if query:
            first, last = (datetime.date.fromisoformat(query[k][0]) for k in ("from", "to"))
            asked.append((last - first).days)
            lines = [_cf_line("2026-11-01")] if first <= datetime.date(2026, 11, 4) <= last else []
        return 200, json.dumps({"success": True, "result": lines}).encode()

    monkeypatch.setattr(service_bills, "transport", answer)
    service_bills.read_all(datetime.datetime(2026, 12, 14, 15, tzinfo=datetime.UTC))
    assert bill("cloudflare", NOV).amount_micros == 1_000_000 and bill("cloudflare", NOV).final
    assert bill("cloudflare", DEC).amount_micros == 0 and not bill("cloudflare", DEC).final
    assert max(asked) <= 30


def test_a_late_billing_day_never_overwrites_an_older_month_with_a_piece_of_it(
    cloudflare, monkeypatch
):
    def answer(method, url, body, headers):
        starts = ["2027-02-28", "2027-03-31"] if "from=" in url else ["2027-04-30"]
        lines = [{"BillingPeriodStart": s, "BilledCost": 1, "ServiceName": "R2"} for s in starts]
        return 200, json.dumps({"success": True, "result": lines}).encode()

    monkeypatch.setattr(service_bills, "transport", answer)
    service_bills.read_all(datetime.datetime(2027, 5, 3, 15, tzinfo=datetime.UTC))
    months = set(ServiceBill.objects.values_list("month", flat=True))
    assert months == {datetime.date(2027, 3, 1), datetime.date(2027, 4, 1)}


def _cloudflare_says(monkeypatch, now_lines, earlier_lines):
    def answer(method, url, body, headers):
        lines = earlier_lines if "from=" in url else now_lines
        return 200, json.dumps({"success": True, "result": lines}).encode()

    monkeypatch.setattr(service_bills, "transport", answer)


def _cf_line(start, **more):
    return {"BillingPeriodStart": start, "BilledCost": 1, "ServiceName": "R2", **more}


@pytest.mark.parametrize(("day", "final"), [(1, False), (2, False), (3, True)])
def test_a_month_end_billing_day_is_final_only_once_it_must_be_over(
    cloudflare, monkeypatch, day, final
):
    # Began February 28: it may bill on the 28th, 29th, 30th or 31st.
    _cloudflare_says(monkeypatch, [], [_cf_line("2027-02-28")])
    service_bills.read_all(datetime.datetime(2027, 4, day, 15, tzinfo=datetime.UTC))
    kept = bill("cloudflare", datetime.date(2027, 2, 1))
    assert kept.final is final and kept.ends_on == datetime.date(2027, 3, 30)


def test_a_period_ends_the_day_before_the_next_one_starts(cloudflare, monkeypatch):
    _cloudflare_says(monkeypatch, [_cf_line("2027-03-30")], [_cf_line("2027-02-28")])
    service_bills.read_all(datetime.datetime(2027, 4, 5, 15, tzinfo=datetime.UTC))
    kept = bill("cloudflare", datetime.date(2027, 2, 1))
    assert kept.final and kept.ends_on == datetime.date(2027, 3, 29)


def test_the_end_cloudflare_gives_is_used(cloudflare, monkeypatch):
    line = _cf_line("2027-02-28", BillingPeriodEnd="2027-03-28T00:00:00Z")
    _cloudflare_says(monkeypatch, [], [line])
    service_bills.read_all(datetime.datetime(2027, 3, 31, 15, tzinfo=datetime.UTC))
    kept = bill("cloudflare", datetime.date(2027, 2, 1))
    assert kept.final and kept.ends_on == datetime.date(2027, 3, 27)


def test_a_charge_with_no_billing_period_is_not_a_bill(cloudflare, monkeypatch):
    line = {"ChargePeriodStart": "2026-12-08", "BilledCost": 1, "ServiceName": "R2"}
    _cloudflare_says(monkeypatch, [line], [])
    assert service_bills.read_all(NOW) == {"cloudflare": "protocol"}
    assert not ServiceBill.objects.exists()


def test_two_reads_never_run_at_once():
    from core.tasks import read_service_bills

    assert read_service_bills.lock == "read_service_bills"


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        ((401, {"message": "no"}), "refused"),
        ((400, {"__type": "ValidationException"}), "protocol"),
        ((404, {}), "protocol"),
        ((400, {"message": "User not enabled for cost explorer access"}), "not_enabled"),
        ((400, {"__type": "DataUnavailableException"}), "not_enabled"),
        ((400, {"__type": "LimitExceededException"}), "busy"),
        ((429, {}), "busy"),
        ((503, {}), "network"),
        ((200, ["not", "a", "bill"]), "protocol"),
        ((200, {"ResultsByTime": "text"}), "protocol"),
        (
            (200, {"ResultsByTime": [{"TimePeriod": {"Start": "2026-12-01"}, "Groups": [
                {"Keys": ["x"], "Metrics": {"UnblendedCost": {"Amount": "NaN", "Unit": "USD"}}}
            ]}]}),
            "protocol",
        ),
        (
            (200, {"ResultsByTime": [{"TimePeriod": {"Start": "2026-12-01"}, "Groups": [
                {"Keys": ["x"], "Metrics": {"UnblendedCost": {"Amount": "1", "Unit": "CNY"}}}
            ]}]}),
            "currency",
        ),
        (urllib.error.URLError("down"), "network"),
        (TimeoutError(), "network"),
    ],
    ids=["401", "bad-request", "404", "not-enabled", "no-data", "limit", "429", "503", "list",
         "text", "nan", "currency", "url-error", "timeout"],
)  # fmt: skip
def test_every_failure_is_a_code_and_plain_words_and_keeps_the_last_figure(
    amazon, fake, caplog, answer, code
):
    service_bills.read_all(NOW - datetime.timedelta(days=7))
    fake.answer["ce.us-east-1.amazonaws.com"] = answer
    assert service_bills.read_all(NOW) == {"amazon": code}
    read = ServiceBillRead.objects.get(service="amazon")
    assert read.code == code and read.ok_at == NOW - datetime.timedelta(days=7)
    assert bill("amazon", NOV).amount_micros == 340_000
    words = service_bills.words("amazon", code)
    assert "Amazon" in words and "{" not in words
    assert SES_SECRET not in caplog.text and SES_KEY not in caplog.text


def test_one_failure_never_stops_the_others(amazon, twilio, fake):
    fake.answer["ce.us-east-1.amazonaws.com"] = RuntimeError("surprise")
    assert service_bills.read_all(NOW) == {"amazon": "protocol", "twilio": "ok"}


def test_nothing_is_read_until_a_service_is_connected(fake):
    assert service_bills.read_all(NOW) == {} and fake.calls == []


def test_a_redirect_is_refused():
    handler = service_bills._NoRedirect()
    assert handler.redirect_request(None, None, 302, "", {}, "https://example.org/") is None


def test_the_weekly_task_reads_the_bills(twilio, fake):
    from core.tasks import read_service_bills

    assert read_service_bills(0) == 1


# --- The Cloudflare token -----------------------------------------------------------------


def test_only_the_worker_opens_the_cloudflare_token():
    assert "CLOUDFLARE_BILLING_TOKEN" in credentials.WORKER_ONLY
    assert not credentials.web_readable("CLOUDFLARE_BILLING_TOKEN")
    assert credentials.BY_KEY["cloudflare_billing"].approval is False


def test_the_cloudflare_test_says_what_it_read(cloudflare, fake):
    result = credential_checks._cloudflare_billing()
    assert result.ok and "$0.45" in result.words
    fake.answer["api.cloudflare.com"] = (403, {"success": False})
    refused = credential_checks._cloudflare_billing()
    assert not refused.ok and "Billing: Read" in refused.words


@pytest.mark.parametrize(
    ("name", "value"),
    [("CLOUDFLARE_BILLING_ACCOUNT_ID", "../zones"), ("CLOUDFLARE_BILLING_TOKEN", "bad token\r\n")],
    ids=["account", "token"],
)
def test_a_badly_formed_cloudflare_entry_is_refused(name, value):
    assert credential_checks._d136_problems("cloudflare_billing", {name: value}, {})
    good = {"CLOUDFLARE_BILLING_ACCOUNT_ID": CF_ACCOUNT, "CLOUDFLARE_BILLING_TOKEN": CF_TOKEN}
    assert credential_checks._d136_problems("cloudflare_billing", good, good) == []


# --- The figures --------------------------------------------------------------------------


def test_amazon_is_an_estimate_until_its_bill_is_read(amazon):
    now = timezone.now()
    emails(5000, now)
    month = costs.first_of(timezone.localdate())
    figure = row("amazon").figures[month]
    assert (figure.micros, figure.kind) == (800_000, costs.ESTIMATED)
    ServiceBill.objects.create(service="amazon", month=month, amount_micros=950_000, read_at=now)
    figure = row("amazon").figures[month]
    assert (figure.micros, figure.kind) == (950_000, costs.BILLED)


def test_email_sent_another_way_is_not_amazons(amazon):
    emails(5000, timezone.now(), provider="smtp2go")
    assert row("amazon").figures == {}


def test_ai_use_is_an_estimate():
    AIUsage.objects.create(feature="assistant", model="m", cost_micros=1_230_000)
    figure = row("gemini").figures[costs.months()[0]]
    assert (figure.micros, figure.kind) == (1_230_000, costs.ESTIMATED)


def test_only_live_stripe_fees_count_and_say_they_are_in_the_books():
    from payments.models import StripeBalanceTransaction as Line

    now = timezone.now()
    Line.objects.create(bt_id="a", type="charge", amount_cents=10000, fee_cents=80,
                        net_cents=9920, created=now, livemode=True)  # fmt: skip
    Line.objects.create(bt_id="b", type="stripe_fee", amount_cents=-200, net_cents=-200,
                        created=now, livemode=True)  # fmt: skip
    Line.objects.create(bt_id="c", type="charge", amount_cents=10000, fee_cents=999,
                        net_cents=9001, created=now, livemode=False)  # fmt: skip
    stripe = row("stripe")
    figure = stripe.figures[costs.months()[0]]
    assert (figure.micros, figure.kind) == (800_000, costs.BILLED)
    assert stripe.in_books
    # Stripe's charge to the account itself never posts, so the page never says it does.
    own = row("stripe_account")
    assert own.figures[costs.months()[0]].micros == 2_000_000 and not own.in_books


def _mailing(board, provider, cents, *, live=True):
    from comms.models import Mailing, ProviderMailing

    with system_access("t"):
        mailing = Mailing.objects.create(
            kind="notice", subject="S", body="B", audience="all", homes_count=1, letters_count=1,
            letter_date=timezone.localdate(), created_by=board,
        )  # fmt: skip
        return ProviderMailing.objects.create(
            mailing=mailing, provider=provider, live=live, estimated_cents=cents, sent_by=board
        )


def test_postgrid_is_an_estimate_until_the_months_bill_is_entered(board):
    from comms.models import PostGridTrueUp

    month = costs.months()[0]
    _mailing(board, "postgrid", 1200)
    _mailing(board, "postgrid", 9900, live=False)  # a test key mails nothing
    figure = row("postgrid").figures[month]
    assert (figure.micros, figure.kind) == (12_000_000, costs.ESTIMATED)
    with system_access("t"):
        entered = PostGridTrueUp.objects.create(
            month=month, bill_cents=1350, estimated_cents=1200, difference_cents=150,
            entered_by=board,
        )  # fmt: skip
    figure = row("postgrid").figures[month]
    assert (figure.micros, figure.kind) == (13_500_000, costs.TYPED)
    with system_access("t"):
        PostGridTrueUp.objects.create(
            month=month, bill_cents=-1350, estimated_cents=-1200, difference_cents=-150,
            entered_by=board, reverses=entered, reason="typo",
        )  # fmt: skip
    assert row("postgrid").figures[month].kind == costs.ESTIMATED


def test_letters_mailed_after_the_postgrid_bill_was_entered_still_count(board):
    from comms.models import PostGridTrueUp

    _mailing(board, "postgrid", 1200)
    with system_access("t"):
        PostGridTrueUp.objects.create(
            month=costs.months()[0], bill_cents=1350, estimated_cents=1200,
            difference_cents=150, entered_by=board,
        )  # fmt: skip
    _mailing(board, "postgrid", 300)
    figure = row("postgrid").figures[costs.months()[0]]
    assert (figure.micros, figure.kind) == (16_500_000, costs.ESTIMATED)


def test_every_connection_is_on_the_page_or_says_why_not():
    known = set(costs.QUIET) | set(costs.NO_COST)
    keys = {k for k in credentials.BY_KEY if k not in credentials.BANK_FEED_CREDENTIALS} | {
        "simplefin"
    }
    assert keys - known == set(), "Give it a row, a QUIET line or a NO_COST reason."
    assert known - set(credentials.BY_KEY) == set()


def test_totals_split_by_where_each_figure_comes_from():
    month = costs.months()[0]
    listed = [
        costs.Row("a", "A", "", {month: costs.Figure(3, costs.BILLED)}),
        costs.Row("b", "B", "", {month: costs.Figure(4, costs.ESTIMATED)}),
        costs.Row("c", "C", "", {month: costs.Figure(5, costs.TYPED)}),
    ]
    assert costs.totals(listed, month) == {"all": 12, "billed": 3, "estimated": 4, "typed": 5}


def test_small_amounts_are_never_shown_as_nothing():
    assert costs.dollars(0) == "$0.00"
    assert costs.dollars(3_000) == "under $0.01"
    assert costs.dollars(1_234_560_000) == "$1,234.56"
    assert costs.dollars(-50_000) == "-$0.05"
    assert costs.dollars(-3_000) == "a credit under $0.01"


# --- Typed prices ---------------------------------------------------------------------------


def _post(client, **data):
    return client.post(URL, data, follow=True)


def _add(client, **changes):
    now = costs.months()[0]
    return _post(client, **{"action": "add", "name": "Domain name", "amount": "12.00",
                            "per": "year", "first_month": f"{now:%Y-%m}", **changes})  # fmt: skip


def test_a_yearly_price_is_spread_over_twelve_months(client, board):
    client.force_login(board)
    page = _add(client).content.decode()
    price = ServicePrice.objects.get()
    assert price.month_micros == 1_000_000 and price.created_by == board
    assert "Domain name" in page and "$1.00" in page
    event = AuditEvent.objects.get(action="core.service_price_added")
    assert event.metadata["amount_cents"] == 1200 and "Domain" not in json.dumps(event.metadata)


@pytest.mark.parametrize(
    "changes",
    [{"name": "  "}, {"name": "x" * 81}, {"amount": "0"}, {"amount": "-5"}, {"amount": "abc"},
     {"amount": "999999999"}, {"per": "week"}, {"first_month": "2001-01"}, {"first_month": "x"}],
    ids=["blank", "long", "zero", "negative", "text", "huge", "week", "old", "no-month"],
)  # fmt: skip
def test_a_bad_price_is_refused(client, board, changes):
    client.force_login(board)
    _add(client, **changes)
    assert not ServicePrice.objects.exists()


def test_stopping_keeps_the_past_and_removing_a_mistake_takes_it_all(client, admin):
    client.force_login(admin)
    _add(client, per="month")
    price = ServicePrice.objects.get()
    _post(client, action="stop", price=price.pk)
    price.refresh_from_db()
    assert price.last_month == costs.months()[0]
    assert row(f"typed-{price.pk}").figures  # this month still counts
    _post(client, action="stop", price=price.pk)  # twice changes nothing
    _post(client, action="remove", price=price.pk)
    assert row(f"typed-{price.pk}") is None
    ended = AuditEvent.objects.filter(action="core.service_price_ended").order_by("pk")
    assert [e.metadata["mistake"] for e in ended] == [False, True]
    assert {e.metadata["last_month"] for e in ended} == {f"{costs.months()[0]:%Y-%m}"}
    _post(client, action="remove", price="9999999999999999999999")  # never a server error


def test_a_price_that_has_not_started_offers_only_remove(client, admin):
    client.force_login(admin)
    page = _add(client, first_month=f"{costs.add_months(costs.months()[0], 1):%Y-%m}")
    html = page.content.decode()
    assert "Remove" in html and "Stop after this month" not in html


# --- The page -------------------------------------------------------------------------------


def test_the_board_and_the_sysadmin_open_it_and_nobody_else(client, admin, board):
    for allowed in (admin, board):
        client.force_login(allowed)
        response = client.get(URL)
        assert response.status_code == 200
        assert "no-store" in response["Cache-Control"]
    others = [
        make_member(lots=[LotFactory()]),
        make_member(roles=[Role.AUDITOR]),
        make_member(roles=[Role.ARC_REVIEWER]),
    ]
    for refused in others:
        client.force_login(refused)
        assert client.get(URL).status_code == 403
        assert client.post(URL, {"action": "read"}).status_code == 403
        assert _add(client).status_code == 403
    assert not ServicePrice.objects.exists()
    client.logout()
    assert client.get(URL).status_code == 302


def test_the_page_says_where_each_figure_comes_from(client, board, amazon, twilio):
    now = timezone.now()
    ServiceBill.objects.create(
        service="twilio", month=costs.months()[0], amount_micros=1_250_000, read_at=now,
        lines=[["Text <b>messages</b>", 1_250_000]],
    )  # fmt: skip
    emails(5000, now)
    client.force_login(board)
    html = client.get(URL).content.decode()
    assert 'data-testid="sc-row-twilio"' in html and "Billed" in html and "$1.25" in html
    assert "Estimated" in html and "$0.80" in html
    assert "Text &lt;b&gt;messages" in html  # a provider's words are data
    for secret in (AUTH, SES_SECRET, SES_KEY, SID):
        assert secret not in html


def test_a_bill_that_cannot_be_read_is_first_on_the_page_with_its_fix(client, admin, amazon):
    ServiceBillRead.objects.create(service="amazon", attempted_at=timezone.now(), code="refused")
    client.force_login(admin)
    html = client.get(URL).content.decode()
    assert "ce:GetCostAndUsage" in html
    assert html.index('data-testid="sc-problems"') < html.index('data-testid="sc-totals"')
    assert costs.card_word() == ("1 bill can't be read", "warning")


def test_a_refused_key_links_the_place_to_fix_it_only_for_a_sysadmin(client, admin, board, twilio):
    ServiceBillRead.objects.create(service="twilio", attempted_at=timezone.now(), code="refused")
    for user, linked in ((admin, True), (board, False)):
        client.force_login(user)
        part = client.get(URL).content.decode().split('data-testid="sc-problem-twilio"')[1]
        part = part.split("</li>")[0]
        assert "Keys and connections" in part and ("<a " in part) is linked


def test_read_now_queues_the_worker_and_asks_no_provider_itself(client, board, amazon, fake):
    client.force_login(board)
    page = _post(client, action="read").content.decode()
    assert "Reading the bills now" in page and fake.calls == []
    assert "already being read" in _post(client, action="read").content.decode()
    events = AuditEvent.objects.filter(action="core.service_bills_requested").order_by("pk")
    assert [e.metadata["queued"] for e in events] == [True, False]


def test_read_now_says_when_amazon_will_be_left_out(client, board, amazon):
    client.force_login(board)
    now = timezone.now()
    ServiceBillRead.objects.create(service="amazon", attempted_at=now, ok_at=now)
    assert "Amazon charges for each read" in _post(client, action="read").content.decode()


def test_read_now_with_nothing_connected_says_so(client, board):
    client.force_login(board)
    assert "No service with a bill to read" in _post(client, action="read").content.decode()
    assert not AuditEvent.objects.filter(action="core.service_bills_requested").exists()


def test_nothing_on_the_page_enters_an_invoice_or_the_books(client, board, twilio, fake):
    from ledger.models_adjustments import JournalEntry
    from operations.models import Invoice

    client.force_login(board)
    _add(client)
    service_bills.read_all(NOW)
    client.get(URL)
    assert not Invoice.objects.exists() and not JournalEntry.objects.exists()


def test_it_opens_from_system_administration_and_from_finance(client, admin, board):
    assert sysadmin.url("costs") == URL == reverse("service_costs")
    client.force_login(admin)
    assert 'data-testid="area-costs"' in client.get(reverse("sysadmin_home")).content.decode()
    client.force_login(board)
    assert URL in client.get(reverse("finance_overview")).content.decode()
    assert "Finance overview" in client.get(URL).content.decode()


# --- Is the Gemini key on a paid plan? (D-AI-PAID-KEY) --------------------------------------------


@pytest.fixture
def gemini(monkeypatch):
    """A key in use, which ``gemini("...")`` changes."""
    from core import ai

    def use(key):
        monkeypatch.setattr(ai, "api_key", lambda: key)

    use("test-key-not-real")
    return use


def test_a_board_member_confirms_the_paid_plan_once_for_the_key_in_use(client, board, gemini):
    from audit.models import AuditEvent
    from core import ai
    from core.models import AIKeyPlan
    from operations import bills

    client.force_login(board)
    page = client.get(reverse("service_costs")).content.decode()
    assert "sc-gemini-paid" in page and "aistudio.google.com/projects" in page
    assert not ai.private_ready() and not bills.ai_ready() and bills.ai_unconfirmed()
    mark = ai.key_mark()
    assert f'name="key" value="{mark}"' in page
    client.post(reverse("service_costs"), {"action": "paid", "key": mark})
    client.post(reverse("service_costs"), {"action": "paid", "key": mark})  # adds nothing
    [row] = AIKeyPlan.objects.all()
    assert row.paid and row.by == board and "real" not in row.fingerprint
    assert ai.private_ready() and bills.ai_ready() and not bills.ai_unconfirmed()
    event = AuditEvent.objects.filter(action="core.ai_key_plan").latest("pk")
    assert event.metadata["paid"] is True and "fingerprint" not in event.metadata
    gemini("another-key-not-real")
    client.post(reverse("service_costs"), {"action": "paid", "key": mark})  # said of the old key
    assert not ai.private_ready()  # a new key asks again
    gemini("test-key-not-real")
    client.post(reverse("service_costs"), {"action": "not_paid", "key": mark})
    assert not ai.private_ready() and AIKeyPlan.objects.count() == 2


def test_a_bill_never_goes_out_on_a_key_nobody_confirmed(gemini, monkeypatch):
    from core import ai

    monkeypatch.setattr(ai, "_post_with_retries", lambda *a, **kw: pytest.fail("sent"))
    with pytest.raises(ai.AIError, match="paid Gemini key"):
        ai.read_bill(b"%PDF-", "application/pdf")


def test_the_bill_goes_with_the_key_that_was_checked(board, gemini, monkeypatch):
    """A key replaced between the check and the send is never used for that bill."""
    from core import ai

    ai.say_paid(True, shown=ai.key_mark(), actor=board)
    keys, sent = iter(["test-key-not-real"]), {}
    monkeypatch.setattr(ai, "api_key", lambda: next(keys, "another-key-not-real"))

    def post(model, data, key, timeout):
        sent["key"] = key
        raise TimeoutError

    monkeypatch.setattr(ai, "_post_with_retries", post)
    with pytest.raises(ai.AIError):
        ai.read_bill(b"%PDF-", "application/pdf")
    assert sent["key"] == "test-key-not-real"


def test_only_a_board_member_says_the_plan_is_paid(client, admin, gemini):
    from core import ai
    from core.models import AIKeyPlan

    client.force_login(admin)
    page = client.get(reverse("service_costs")).content.decode()
    assert "sc-gemini-plan" in page and "sc-gemini-paid" not in page
    assert client.post(reverse("service_costs"), {"action": "paid"}).status_code == 403
    assert not AIKeyPlan.objects.exists() and not ai.private_ready()
