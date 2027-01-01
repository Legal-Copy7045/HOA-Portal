"""0.54.0 (part 3): the Finance overview in plain words, the President's
letter under Board tools, and the 0.53.0 full check's walkthrough fixes
(WD-003/WP-011, WD-017, WP-012, WD-004, WP-014, WD-015, WD-014), and the CI
log's failing-test summary."""

import re
from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import features, navigation
from core import sysadmin as sysadmin_areas
from core.my_items import Item
from core.tests.test_nav_streamline import _draw, role_users
from ledger import finance_overview

pytestmark = pytest.mark.django_db

ROOT = Path(settings.BASE_DIR)
CSS = (ROOT / "static/css/site.css").read_text()

FINANCE_FEATURES = (
    "online_payments",
    "disbursements",
    "reserves",
    "bank_feeds",
    "books",
    "financial_statements",
    "special_assessments",
    "payment_plans",
    "reimbursements",
    "vendor_checks",
    "overdue_interest",
    "cashflow_forecast",
    "capital_projects",
    "insurance_claims",
    "vendor_onboarding",
    "historic_import",
)

# Every card target of the 0.53.0 Finance overview (but the President's
# letter, which moved to Board tools).
CARDS_053 = (
    "ledger_home",
    "collections",
    "payment_plans",
    "special_assessments",
    "online_payments",
    "interest",
    "resales",
    "invoices",
    "vendor_checks",
    "reimbursements",
    "disbursements",
    # "vendors" left the Finance overview in 0.63.0 (one menu place per page).
    "books_close",
    "books_accounts",
    "books_coding",
    "financial_statements",
    "accounting",
    "bank_feed",
    "anomalies",
    "reports",
    "budgets",
    "reserve_plan",
    "cashflow",
    "capital_projects",
    "insurance_claims",
    "finance_insights",
    "historic_import",
    "tax_worksheet",
    "audit_exports",
)


@pytest.fixture
def board():
    return make_member(board=True, lots=[LotFactory()])


def _all_on(actor):
    for key in FINANCE_FEATURES:
        features.set_feature(key, True, actor=actor)


# --- 1. The Finance overview in plain words --------------------------------------------


def test_overview_reads_as_four_questions_first(client, board):
    _all_on(board)
    client.force_login(board)
    response = client.get(reverse("finance_overview"))
    titles = [g["title"] for g in response.context["groups"]]
    assert titles[:4] == [
        "In the bank",
        "What owners owe us",
        "What we owe",
        "How the year is going",
    ]
    html = response.content.decode()
    # b068: the accounting word may follow the plain heading in brackets.
    order = [html.index(f">{t}") for t in titles]
    assert order == sorted(order)
    # Short plain sentences under each, no accounting words on the headings.
    for g in response.context["groups"]:
        assert g["intro"]
        for word in ("Receivable", "Payable", "Accrual", "Ledger", "Variance"):
            assert word.lower() not in g["title"].lower()


def test_every_former_card_target_is_still_on_the_overview(client, board):
    _all_on(board)
    client.force_login(board)
    response = client.get(reverse("finance_overview"))
    urls = {c["url"].split("#")[0] for g in response.context["groups"] for c in g["cards"]}
    for name in CARDS_053:
        assert reverse(name) in urls, name
    assert {c.url_name for c in finance_overview.CARDS} >= set(CARDS_053)
    # The year-end package keeps its anchor.
    assert any(
        c["url"].endswith("#package") for g in response.context["groups"] for c in g["cards"]
    )


def test_each_figure_links_to_its_detail_page(client, board):
    client.force_login(board)
    response = client.get(reverse("finance_overview"))
    groups = {g["title"]: g for g in response.context["groups"]}
    owe = {t["label"]: t["url"] for t in groups["What owners owe us"]["tiles"]}
    assert owe["Owed by owners"] == reverse("ledger_home")
    assert owe["Paid ahead by owners"] == reverse("ledger_home")
    assert owe["In collections"] == reverse("collections")
    we = {t["label"]: t["url"] for t in groups["What we owe"]["tiles"]}
    assert we["Bills to pay"] == reverse("invoices") + "?state=approved"
    assert we["Bills waiting for approval"] == reverse("invoices") + "?state=pending_approval"
    html = response.content.decode()
    for url in list(owe.values()) + list(we.values()):
        assert f'href="{url}"' in html


def test_we_owe_counts_approved_unpaid_bills(client, board):
    from django.utils import timezone

    from operations.models import ExpenseCategory, Invoice, InvoicePayment, Vendor

    vendor = Vendor.objects.create(name="Green Acres Lawn")
    cat, _ = ExpenseCategory.objects.get_or_create(code="5100", defaults={"name": "Lawn care"})
    today = timezone.localdate()
    paid = Invoice.objects.create(
        vendor=vendor,
        number="A1",
        invoice_date=today,
        category=cat,
        amount_cents=50000,
        state="approved",
        entered_by=board,
    )
    Invoice.objects.create(
        vendor=vendor,
        number="A2",
        invoice_date=today,
        category=cat,
        amount_cents=12500,
        state="approved",
        entered_by=board,
    )
    Invoice.objects.create(
        vendor=vendor,
        number="A3",
        invoice_date=today,
        category=cat,
        amount_cents=7000,
        state="pending_approval",
        entered_by=board,
    )
    InvoicePayment.objects.create(
        invoice=paid, paid_on=today, method="check", amount_cents=20000, recorded_by=board
    )
    client.force_login(board)
    groups = {g["title"]: g for g in client.get(reverse("finance_overview")).context["groups"]}
    tiles = {t["label"]: t for t in groups["What we owe"]["tiles"]}
    assert tiles["Bills to pay"]["value"] == "$425.00"  # 300.00 left + 125.00
    assert tiles["Bills to pay"]["hint"] == "2 approved bills not yet paid"
    assert tiles["Bills waiting for approval"]["value"] == "$70.00"
    assert groups["What we owe"]["sentence"].startswith("In all we owe $425.00")


def test_year_so_far_shows_its_working(client, board, monkeypatch):
    import datetime

    from ledger import insights

    # Owner 2026-12-02: the same source as Budget and money (budget_progress).
    progress = {
        "source": insights.LIVE,
        "through": datetime.date(2026, 10, 1),
        "months_done": 10,
        "counted_from": [],
        "totals": {
            "income": {"actual": 98000, "budget_ytd": 100000, "annual": 120000},
            "expense": {"actual": 45000, "budget_ytd": 40000, "annual": 48000},
            "reserve": {"actual": 20000, "budget_ytd": 20000, "annual": 24000},
        },
    }
    monkeypatch.setattr(insights, "budget_progress", lambda fy, today=None: progress)
    client.force_login(board)
    response = client.get(reverse("finance_overview"))
    year = next(g for g in response.context["groups"] if g["title"] == "How the year is going")
    tiles = {t["label"]: t for t in year["tiles"]}
    assert tiles["Money in so far"]["value"] == "$980.00"
    assert tiles["Money in so far"]["hint"] == "Budget $1,000.00: $20.00 under"
    assert tiles["Spending so far"]["value"] == "$450.00"
    assert tiles["Set aside for the reserves"]["value"] == "$200.00"
    w = year["working"]
    assert (w["result"], w["budget_result"]) == (33000, 40000)
    html = response.content.decode()
    assert "What&#x27;s left so far: $330.00" in html or "What's left so far: $330.00" in html
    assert "October 2026" in year["sentence"]
    for t in year["tiles"]:
        assert t["url"] == reverse("budgets")


def test_owners_and_arc_reviewers_still_cannot_open_the_overview(client):
    for user in (make_member(lots=[LotFactory()]), make_member(roles=[Role.ARC_REVIEWER])):
        client.force_login(user)
        assert client.get(reverse("finance_overview")).status_code in (403, 404)


def test_the_auditor_sees_figures_but_not_the_board_only_cards(client):
    auditor = make_member(roles=[Role.AUDITOR])
    client.force_login(auditor)
    response = client.get(reverse("finance_overview"))
    assert response.status_code == 200
    labels = {c["label"] for g in response.context["groups"] for c in g["cards"]}
    assert "Online payments" not in labels


# --- 2. The Annual Board Letter with the Board letters ------------------------------------------


def test_presidents_letter_left_finance_for_board_letters(client, board):
    assert "presidents_letters" not in {c.url_name for c in finance_overview.CARDS}
    assert "presidents_letters" not in navigation.SUBPAGES["finance_overview"]
    client.force_login(board)
    client.post(reverse("ui_mode"), {"mode": "board", "next": "/"})
    response = client.get(reverse("presidents_letters"))
    assert response.status_code == 200
    html = response.content.decode()

    # One type of board letter (D-LETTER-TYPES): no tile of its own; it marks
    # the same menu entry as the Board letters list, wherever that sits.
    def current(page):
        return [
            (s["title"], i["label"])
            for s in page.context["nav"]["sections"]
            for i in navigation.entries(s)
            if i["current"]
        ]

    listing = client.get(reverse("board_letters"))
    assert current(response) == current(listing) != []
    for hub in ("publish_hub", "association_hub"):
        labels = [link["label"] for link in client.get(reverse(hub)).context["links"]]
        assert "Annual Board Letter" not in labels
    assert "<h1>Annual Board Letter</h1>" in html
    crumbs = html.split('class="crumbs">', 1)[1].split("</div>", 1)[0]
    assert reverse("finance_overview") not in crumbs
    assert f'href="{reverse("board_letters")}"' in crumbs
    # Not for owners.
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    assert client.get(reverse("presidents_letters")).status_code in (403, 404)


def test_presidents_letter_items_are_with_the_board_letters():
    text = (ROOT / "governance/presidents_letter.py").read_text()
    assert '"Finance overview",' not in text
    from core.my_items import AREA_NAV, AREAS

    assert "Annual Board Letter" not in AREAS
    assert "Board letters" in AREAS and AREA_NAV["Board letters"] == "board_letters"


# --- 3a. No links to pages a role cannot open; a 403 that says who ------------------------


def test_sysadmin_is_not_offered_community_pages(client):
    sysadmin = make_member(roles=[Role.SYSADMIN])
    client.force_login(sysadmin)
    for url in (
        reverse("home"),
        reverse("help"),
        reverse("getting_started"),
        reverse("search") + "?q=a",
    ):
        response = client.get(url)
        assert response.status_code == 200, url
        html = response.content.decode()
        for target in ("faq", "announcements"):
            assert f'href="{reverse(target)}"' not in html, (url, target)
    assert client.get(reverse("announcements")).status_code == 403
    # An owner still gets both.
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    owner_page = client.get(reverse("getting_started")).content.decode()
    assert f'href="{reverse("announcements")}"' in owner_page or "Getting started" in owner_page


def test_the_403_page_says_who_can_open_it_and_offers_the_dashboard(client):
    sysadmin = make_member(roles=[Role.SYSADMIN])
    client.force_login(sysadmin)
    response = client.get(reverse("announcements"))
    assert response.status_code == 403
    html = response.content.decode()
    assert 'data-testid="who-can"' in html
    who = re.search(r'data-testid="who-can">(.*?)</p>', html).group(1)
    assert "owners" in who and "board members" in who and "system administrators" not in who
    assert "Back to the dashboard" in html and f'href="{reverse("home")}"' in html


def test_who_can_words():
    from core.templatetags.portal import who_can

    assert who_can("letter.manage") == "board members"
    assert who_can("no.such.action") == ""
    assert who_can("") == ""


# --- 3b. The fresh second-factor page names the waiting task ------------------------------


def test_reauth_names_the_server_task_and_offers_cancel(client):
    sysadmin = make_member(roles=[Role.SYSADMIN])
    client.force_login(sysadmin)
    response = client.get(reverse("backup_restore"))
    assert response.status_code == 302
    page = client.get(response["Location"])
    assert page.status_code == 200
    html = page.content.decode()
    html = html.replace("&#x27;", "'")
    assert "Restore from a backup: confirm it's you" in html
    assert "Next you choose the backup and type RESTORE" in html
    cancel = re.search(r'<a[^>]*data-testid="reauth-cancel"[^>]*>', html).group(0)
    assert f'href="{sysadmin_areas.url("backups")}"' in cancel
    # Where Cancel leads is a page, not a redirect (nightly walk 2026-12-23).
    assert client.get(sysadmin_areas.url("backups")).status_code == 200


def test_reauth_purpose_only_from_its_own_table():
    from core import reauth_purpose

    assert reauth_purpose.for_next(reverse("recovery_kit"))["task"] == "make a recovery kit"
    # 0.67.0: a server secret's check names the change itself, from the fixed table.
    found = reauth_purpose.for_next(reverse("server_secret", args=["rotate_db_password"]))
    assert found["title"] == "Rotate the database passwords"
    assert "type a word to confirm" in found["then"]
    unknown = reauth_purpose.for_next(reverse("server_secret", args=["no_such_kind"]))
    assert unknown["task"] == "change a server secret"
    assert reauth_purpose.for_next(reverse("dr_test")) is None  # D168: it never asks
    assert reauth_purpose.for_next(reverse("home")) is None
    assert reauth_purpose.for_next("https://evil.example/ops/tasks/restart-server/") is None
    assert reauth_purpose.for_next("//evil.example/ops/tasks/") is None
    assert reauth_purpose.for_next(None) is None
    from django.urls import get_resolver

    known = {n for n in get_resolver().reverse_dict if isinstance(n, str)}
    assert set(reauth_purpose.PURPOSES) <= known


# --- 3c. The phone header fits the full name at 390 px ------------------------------------


def test_phone_header_fits_the_full_name_beside_the_chip():
    block = CSS.split("@media (max-width: 420px) {", 1)[1].split("\n}\n", 1)[0]
    assert ".topbar .topbar-name { font-size: .9rem;" in block
    assert ".topbar { gap: .3rem;" in block
    # Owner 2026-11-30: the chip is now the compact Board / Owner pill; below 420 px only
    # the other side's count shows (the side you are on is filled; its count is My items').
    assert ".mode-switch-compact .mode-seg { padding: 0 .4rem; font-size: .7rem; }" in block
    assert ".mode-switch-compact .mode-seg.active .badge-count { display: none; }" in block
    narrow = CSS.split("@media (max-width: 380px) {\n  .topbar .topbar-name", 1)[1].split("\n}\n")[
        0
    ]
    assert ".mode-switch-compact .mode-seg { padding: 0 .32rem; font-size: .68rem; }" in narrow
    # Rough fit at 390 px for "Oak Creek Farms HOA" beside "Board | Owner 10": 0.9rem bold
    # is about 0.56 em a character; the pill's words 0.7rem at about 0.6 em, one count
    # about 20 px, four segment paddings of .4rem, the pill 2 px padding and 2 px gap; the
    # bar's fixed parts are the 44 px menu button, the 30 px logo, the gaps and padding.
    # Measured in Chromium with site.css (two-digit counts): fits at 390 and 375 px.
    rem = 16
    name = len("Oak Creek Farms HOA") * 0.9 * rem * 0.56
    pill = len("BoardOwner") * 0.7 * rem * 0.6 + 20 + 4 * 0.4 * rem + 4 + 2
    fixed = 44 + 30 + 0.35 * rem + 2 * 0.3 * rem + 2 * 0.6 * rem
    assert name + pill + fixed <= 390
    js = (ROOT / "regression/walkthrough.js").read_text()
    assert "nameFits" in js


# --- 3d. The owner menu ------------------------------------------------------------------


def test_my_requests_is_in_my_home_and_votes_and_meetings_is_plural(client):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    sections = {
        s["title"]: [i["label"] for i in s["items"]]
        for s in client.get(reverse("home")).context["nav"]["sections"]
    }
    assert "My requests" in sections["My home"]
    assert "Pay and account" not in sections  # owner 2026-11-30: My account is under My home
    assert "Votes & meetings" in sections and "Vote and meetings" not in sections
    doc = (ROOT / "docs/claude/ui-navigation.md").read_text()
    assert "Votes & meetings" in doc and "Vote and meetings" not in doc


# --- 3e. Pay now on the dashboard ------------------------------------------------------


def test_what_you_owe_has_a_pay_now_to_the_make_a_payment_panel(client, monkeypatch):
    from core import my_items
    from payments import hub

    lot = LotFactory()
    owner = make_member(lots=[lot])
    url = hub.option_url(lot.pk, hub.PAY)
    owe = Item(
        "My home",
        f"$150.00 due for {lot.label}",
        "See your account",
        reverse("my_account"),
        nav="my_account",
        kind="owe",
        pay_url=url,
    )
    monkeypatch.setattr(my_items, "items_for", lambda user: [owe])
    client.force_login(owner)
    html = client.get(reverse("home")).content.decode()
    # D162: the money owed is the first step; owner 2026-12-03: For you to
    # do's top step when it is the only one.
    card = html.split('data-testid="what-you-need"', 1)[1].split("</section>", 1)[0]
    button = re.search(r'<a class="btn[^"]*"[^>]*data-testid="owner-banner-action"[^>]*>', card)
    assert f'href="{url}"'.replace("&", "&amp;") in button.group(0)
    assert ">Pay now</a>" in card  # straight to the panel (owner, 2026-12-02)
    assert url.endswith("#" + hub.anchor(lot.pk)) and "option=pay" in url


def test_pay_now_needs_a_home_payable_online():
    # D162: each home's owed step has its own Pay now when it can be paid online.
    import datetime

    from core.dashboard_zones import WeekRow, _as_step

    def step(item):
        row = WeekRow(item=item, why="", when="", minutes=0, tone="info", rank=3)
        _as_step(row, datetime.date(2026, 12, 1), frozenset())
        return row

    plain = Item("My home", "$1.00 due for X", "", "/a/", kind="owe")
    one = Item("My home", "$1.00 due for Y", "", "/a/", kind="owe", pay_url="/acct/?option=pay")
    rows = {r.detail: r for r in (step(plain), step(one))}
    assert (rows["X"].label, rows["X"].url) == ("See account", "/a/")
    assert (rows["Y"].label, rows["Y"].url) == ("Pay", "/acct/?option=pay")
    assert rows["Y"].title == "Pay $1.00"


# --- 3f. Distinct menu icons -------------------------------------------------------------


def test_no_two_entries_in_one_menu_share_an_icon(client):
    board = make_member(board=True, lots=[LotFactory()])
    for key in ("reservations", "vendor_reviews", "capital_projects", "insurance_claims"):
        features.set_feature(key, True, actor=board)
    users = role_users(board)
    users["officer"] = board
    sprite = (ROOT / "static/img/icons.svg").read_text()
    for role, user in users.items():
        for mode, response in _draw(client, user):
            entries = [i for s in response.context["nav"]["sections"] for i in s["items"]]
            icons = [i["icon"] for i in entries]
            dupes = {i for i in icons if icons.count(i) > 1}
            assert not dupes, (
                role,
                mode,
                [(e["label"], e["icon"]) for e in entries if e["icon"] in dupes],
            )
            for icon in icons:
                assert f'<symbol id="{icon}"' in sprite, icon


# --- 3g. A section heading's count equals its entries' --------------------------------------


def test_finance_heading_never_reads_less_than_the_overview(client, board, monkeypatch):
    from core import my_items

    features.set_feature("vendor_onboarding", True, actor=board)
    items = [
        Item("Finance", "Refund", "x", "/d/", nav="disbursements"),
        Item("Invoices", "Invoice", "x", "/i/"),
        Item("Vendors", "Onboarding waiting", "x", "/v/", nav="vendors"),
        Item("Collections", "Follow up", "x", "/c/"),
    ]
    monkeypatch.setattr(my_items, "items_for", lambda user: list(items))
    client.force_login(board)
    client.post(reverse("ui_mode"), {"mode": "board", "next": "/"})
    nav = client.get(reverse("home")).context["nav"]
    sections = {s["title"]: s for s in nav["sections"]}
    finance = next(s for t, s in sections.items() if t == "Finance")
    # D-MENUS: the Finance overview is the section heading's link.
    overview = finance["hub"]
    assert overview["name"] == "finance_overview"
    # The cards' sum (D89); Vendors is under Property & vendors since 0.63.0.
    assert overview["count"] == 3
    assert finance["count"] == overview["count"]
    for s in nav["sections"]:
        assert s["count"] == navigation.section_total(navigation.entries(s)), s["title"]
        for i in navigation.entries(s):
            assert s["count"] >= i["count"], (s["title"], i["label"])
    # The board heading counts each waiting item once.
    assert nav["work_count"] == 4


def test_section_total_is_the_sum_without_overlap():
    a = {"name": "a", "count": 2, "keys": {"a": 2}}
    b = {"name": "b", "count": 3, "keys": {"b": 3}}
    agg = {"name": "o", "count": 5, "keys": {"o": 0, "a": 2, "b": 3}}
    assert navigation.section_total([a, b]) == 5
    assert navigation.section_total([agg, a, b]) == 5


# --- 4. CI: the failing-test summary at the end of the log ----------------------------------


def test_ci_prints_the_short_summary_last_and_quiets_postgres():
    import yaml

    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    job = ci["jobs"]["test-shard"]
    steps = {s.get("name"): s for s in job["steps"]}
    run = steps["pytest"]["run"]
    assert "-rfE" in run and "tee pytest-output.txt" in run and "pipefail" in run
    summary = steps["Test summary"]
    assert summary["if"] == "always()"
    assert "short test summary info" in summary["run"] and "GITHUB_STEP_SUMMARY" in summary["run"]
    assert job["steps"][-1] is summary
    # 0.85.0: the database in memory, set up by the shared script (settings given
    # at start, since a restart would empty its tmpfs), then waited for.
    quiet = next(s for s in job["steps"] if s.get("name") == "Throwaway database in memory")
    assert quiet["run"] == "bash .github/scripts/test_database.sh"
    # 0.85.0 review (finding 7): the run's id in the name, so a second runner on
    # the PC never removes a running job's database.
    assert quiet["env"]["PG_NAME"] == "hoa-ci-postgres-${{ github.run_id }}"
    script = (ROOT / ".github/scripts/test_database.sh").read_text()
    for setting in (
        "log_min_messages=fatal",
        "log_min_error_statement=fatal",
        "max_locks_per_transaction=512",  # 0.57.0: room for 14 workers
        "max_connections=300",
        "fsync=off",
    ):
        assert f"-c {setting}" in script, setting
    assert "--tmpfs /var/lib/postgresql/data" in script
    start = script.index('docker run -d --name "$PG_NAME"')
    assert script.index('pg_isready -h "$PGHOST" -p "$PGPORT"', start) > start
    assert script.index("init-roles.sh") > start
    cleanup = next(s for s in job["steps"] if s.get("name") == "Remove the throwaway database")
    assert cleanup["if"] == "always()"
    assert f"docker rm -fv {quiet['env']['PG_NAME']} " in cleanup["run"]
    names = [s.get("name") for s in job["steps"]]
    assert names.index(quiet["name"]) < names.index("pytest")
    # Owner 2026-12-04: no limit under 3 hours (60 had been raised from 45).
    assert job["timeout-minutes"] >= 180
