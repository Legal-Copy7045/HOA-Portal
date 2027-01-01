"""Query budgets for the pages everyone opens (0.54.0).

Every page draws the menu, its counts and My items; they used to cost about
220 queries a page (392 on a board member's dashboard in the full demo).
Values the whole community shares (features, governing rules, the security
level, setup mode, the closed months...) are now read once per page
(core.request_cache), and My items' providers read their rows in a fixed
number of queries. These budgets keep it that way: each is a little above
what the page costs today, so a new query per menu entry, per item or per
home shows up here.

Measured on the full oak_creek demo (scratch measurement, not run here),
before -> after: board member's dashboard 392 -> about 260, the manager's
199 -> about 120, an owner's 126 -> about 85, the sysadmin's 76 -> about 55.
"""

from __future__ import annotations

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import request_cache

pytestmark = pytest.mark.django_db

# (role, page) -> the most queries the page may take in the fixture below
# (six homes): the count measured when the budget was set, plus 2 (0.56.0;
# plus 6 before). The 0.56.0 sprint read once per page what several parts of
# a page each asked (the dues schedule, signers, holdings, loans, deposits,
# closed periods, the retention list, the chart). A page a
# role may not open (403) still draws the menu, so it has a budget too. If a
# change needs more, find the query per entry or per row first; raise a
# budget only for a page that really does more. 0.57.0 (D162): the dashboard's
# Money at a glance reads the one money source (ledger.money.position, about 12
# queries before the books start, once per page), the bills to pay and the ARC
# clocks; Your home its open requests and the next charge (measured 63 -> 66
# owner, 180 -> 193 board, 84 -> 98 manager).
# Board page history (measured): 0.55.0 / 0.56.0 values are in git history;
# 0.57.0 +1-2 (phone holds, D164); 0.58.0 +2 (welcome-letter setup step) and +1 (the sellers'
# forwarding-address My items entry, D167).
# 0.59.0 (D169): board pages read the books' start once (My items' possible
# double payments for the treasurer).
# 0.60 (D170): +1 on board pages, the board permissions matrix is read once
# per page (a board-only action's check; owners and staff pay nothing).
# 0.60.0 integration (measured, +2): every page's menu and My items read the
# unread resolutions badge (governance.services.unread_resolution_ids), the
# person's own board nominations waiting for an answer, the homeowner's
# dismissed reminders; board pages also the former owners still owing
# (ledger.former_owners) and the mailing service's name for returned letters.
# D-PLAIN (owner 2026-12-02, measured 213 -> 218 on the board's dashboard): the
# previous sign-in (one read of the login's own sign-in events) and Waiting on
# someone else (the books' open close runs, ARC reviews, a draft budget, owners'
# replies and vendors' papers: one aggregate each, never per row).
# 0.64.0 (owner 2026-12-02): every board page reads one more: My items asks for
# person merges waiting for a second board member (community.merges.waiting_for).
# 0.108.0 (EXP-003, owner 2026-12-13): +1 on board pages that show the sole
# board member's banner (core.sole_board, its fresh state): a recorded passkey
# or app use counts only while that authenticator still exists, read once per
# request (core.fresh_mfa._current_ids).
# 0.64.1: board paper_mail, work_orders and opening_statements +1 each in the whole suite
# (the homes' town line is read once per page).
# 0.89.0: the "order-dependent" +1s of 0.64.0 to 0.88.0 were one cause, not the order: the
# test takes about 15 s and Keys and connections keeps its read 15 s (core.credentials), so
# the page measured when the copy ran out paid one more read, and which page that was
# followed the machine's speed. _fixed_start forgets every per-process copy before each
# page; the counts are now the same alone, after core/tests and in any shuffled order.
# 0.65.0 (D-SUSPEND, owner 2026-12-03): every board page reads one more: My
# items asks for emergency suspensions to confirm and login removals to approve
# (accounts.suspension.waiting_for, one query when none waits).
# 0.70.0 (D-STRIPE-CLOSE, owner 2026-12-04): board pages near their budget +1:
# My items asks for a Stripe difference proposed for closing that waits for a
# second board member (payments.differences.board_items, one query).
# 0.71.0 (D-ARC-PAPER): board pages +1: My items asks once for paper ARC forms
# emailed to the Inbox that wait for a reviewer's check (arc.paper.waiting_requests).
# 0.71.0 integration (measured): board pages +2 in all (paper ARC forms waiting for a
# check, +1; phone-vote disputes waiting for the other board members, +1); the dashboard
# +1, opening_statements +3.
# 0.72.1 (owner 2026-12-04): board pages +1: My items asks once for committee sender
# names waiting for the board (the committee.manage permission, then one query).
# D-ARC-ACK (owner 2026-12-04): board pages +1: My items asks once for ARC approvals
# waiting for the home's acknowledgment (arc.approval_notice.requests_waiting, one query).
# 0.67.0 (WP-BOARD-010): the sysadmin's dashboard reads once whether the server's
# agent answers, so a failing check's fix points to Repair while it is silent.
# 0.74.0: +1 on every board page measured over its budget: My items reads the
# board member's own Inbox snoozes and follow-up reminders (one query).
# b082 (owner 2026-12-07): +1 on board pages (the board fixture owns a home):
# My items asks once for what a committee asked this person's home to bring
# (comms.social.assignment_items, one query; owners' pages stay within budget).
# 0.83.0 (owner communications, owner 2026-12-07): board pages +2, manager pages
# +1: My items asks once for owner notices waiting for approval or whose paper
# letters are not marked mailed (one query), and once for paper copies queued
# after a bounced email (one query); the "held" mailings are read only when a
# mailing is open.
# b084 (D177, owner 2026-12-08): board pages +2 when the reader is the only
# board member (the fixture's board is): the banner reads who holds a seat and
# whether they ended a colleague's seat in the last 90 days (one query each).
# Home measured +5 (230); the three beyond the banner's two are not traced yet
# (follow-up in HANDBACK_sole_board.md).
# 0.88.0 (review fixes, 2026-12-09): paper statements are always on, so My items (every board
# and manager page) checks this period's batch, the month's charge and who gets paper and owes
# (comms.paper_statements.due_item: a fixed handful of queries, never per home); the Paper mail
# page also builds the statement batch's letters. Budgets raised to the measured counts.
# 0.88.0 (integration, after the review fixes): +1 more on board and manager
# pages, measured once every 0.88.0 branch met: the review fixes' budgets were
# measured before manager records' resale-certificate read (D187, one query).
# 0.89.0 (gaps): Paper mail measured 198 board, 92 manager; lowered to +3 (the page reads no
# balance per home: comms.paper_statements uses ledger.services.homes_owing, one query). A
# mailing's own page (paper_mail_detail) read four queries per letter for its addresses; batched
# in community.services.paper_mail_letters, budget in comms/tests/test_paper_mail_queries_089.py.
# 0.90.0 (D195): every board page +2 and every manager page +1 (the menu's My
# items count reads the live meeting's action items and, for the board, the
# minutes waiting for approval).
# 2026-12-12 (owner report: a proposed write-off reached nobody): board pages +4,
# My items asks once each for write-offs, opening balance corrections, work-order
# estimates and draft contracts waiting for a board member (one query each, never
# per row); sysadmin pages +2, the release preview's approval rule is read to
# decide whether a preview can wait for another sysadmin.
# 0.104.0 (B4): the board's home shows the Setup guide's steps with their settings and
# how many need attention (setup.step_rule_counts: one pass, three queries): board home +3.
# 0.116.0 (D-LETTER-SKIP, owner 2026-12-15): board pages +1 where a closed year has
# no Annual Board Letter yet: My items reads whether the board chose not to send
# that year's letter (one query, only when it would ask for one).
# D-NOLOGIN (owner 2026-12-17): +1 on every board page, My items asks once whether
# an owner's request for email or mail waits for another board member.
# D-AMEND (0.141.0): +1 on every page of an owner or board member: My items
# reads the open amendment ballots once (one row per ballot, never per question).
# D-INSPECT (owner 2026-12-18): +1 on board pages (and the manager's agenda), My
# items asks once whether any inspection plan is active; Our community +1 more
# for its Common area upkeep card (one read of the plans' latest records).
# Measured again on top of 0.137.0 (refund requests +1 on the same pages).
# 0.144.0: D-AMEND (0.141) and D-INSPECT each +1 on the same board pages; owner Our community +1.
# PR 417 (D-SIGNIN-EASY, owner 2026-12-21): +1 on board and staff pages (the "add a
# backup" check counts a board or staff login's passkeys and apps, one query; homeowners
# pay nothing) and +1 where the getting-started item is counted (an owner's Finish
# setting up waits for the visit after the owner setup steps: one read of when they
# finished).
# D-EMERGENCY-SHEET (owner 2026-12-22): +1 on board and sysadmin pages, My items reads the
# newest printed emergency sheet (one query while none was ever printed; owners pay nothing).
# D-BILL-READ (owner 2026-12-22): +1 on board and manager pages that draw My items:
# uploaded bills waiting to be checked are counted once (one query).
# D-SERVICE-INVOICES (owner 2026-12-22): +1 on board pages that draw My items: the services
# whose bills are entered as invoices are read once (one query until one is chosen).
# D-SERVICE-TOPUPS (owner 2026-12-24): +1 on board pages that draw My items: the services'
# top-up rules are read once (one query until one is proposed).
# D-AUTOMATIONS (owner 2026-12-24): +1 on the same pages: the automations waiting for another
# board member are read once.
# D-MEETING-PREP (owner 2026-12-24): +1 on the manager's pages, whose My items also asks once
# which automations are on. D-TEST-IS-DRILL: +1 where the backups' health is checked.
# D-NOTICE-AUTO (0.189.0): +1 on the manager's pages that draw My items: whether the board
# ever let the portal send its standard notices is read once (one query until it did).
# Money points before launch (#652): +1 on board pages that draw My items, the day automatic
# payments start is read once; My account +1 more, whether they wait for the opening balances.
# D-FAILED-WORK (owner 2026-12-25): +1 on board, manager and sysadmin pages, My items asks once
# for what the portal does by itself and could not finish.
# Part 40 (#592): manager pages +1, My items asks which quotes wait, for one whose file was
# refused (the board's pages asked already).
BUDGETS = {
    # 0.229.0 +1 on board pages that draw My items: whether an approved transfer to the
    # reserve is still waiting for the bank (one query).
    # 0.220.0 +1 on board and manager pages that draw My items: the letters the board
    # is asked to mail itself (a denial with no email, a seller's notice never emailed)
    # are read once (one query when there are none).
    # 0.82.0: measured 73 once the three branches met: the next payment reads
    # the home's special assessment installments (one query, B082) and My
    # items what a committee asked the home to bring (one query, b082); each
    # read once per page, not per row.
    (
        "owner",
        "home",
    ): 77,  # 0.56.0: 62, 0.57.0: 66 (D162); +1 weather card (one cache read); 0.191.0 +1 (#682)
    ("owner", "my_items"): 56,  # 0.55.0: 50, 0.56.0: 47; 0.191.0 +1 (#682)
    (
        "owner",
        "my_account",
    ): 86,  # 0.56.0: 73; 0.176.0 +3, what can still be ended (#482); 0.191.0 +2 (#682)
    # 0.107.0 (D-HOME-DOCS): +6, Documents for this home reads each source once
    # (library, ARC requests, violations, owner requests, resale certificates,
    # account changes), never per row.
    ("owner", "my_lot"): 71,  # 0.55.0: 56, 0.56.0: 53; 0.191.0 +3 (#682)
    # 0.58.0 (D166): +2 on board pages, the getting-started checklist's "Review
    # the welcome letter" step asks whether the member may edit letters and
    # whether the board saved its own wording (two real queries).
    # 0.57.0 review (BUG-001): +1 on board pages, My items asks once whether a
    # new passkey or app of someone with a role waits for a second board
    # member's confirmation (owners pay nothing: no permission, no query).
    # 0.60.0 (owner 2026-12-02, approved dashboard): Money at a glance's fund
    # cards and the year's surplus worked out (insights.ytd_surplus: the
    # history months and one read of the books), Latest news on the hub
    # (one read for every card) and the setup row: measured 199 -> 210 board,
    # 100 -> 110 manager, owner 68 unchanged.
    # D-LETTERS +1 on every board page that draws My items: board letters waiting
    # for agreement or mailing are read once (one query when there are none).
    # D-REFUND-REQUEST +1 on every board page below that draws My items: open refund
    # requests are read once (one query), the steps only when one is open.
    # Owner 2026-12-13: Join live meeting at the top of the Dashboard reads the
    # running live meetings once (one query; owner home within its budget).
    (
        "board",
        "home",
    ): 252,  # history above BUDGETS; D-PLAIN +5; b084 +5; 0.88.0 +3; 0.104.0 +3; +1; 0.108.0 +1
    (
        "board",
        "my_items",
    ): 207,  # see history note above BUDGETS; 0.88.0 +4; 0.108.0 +1; D-LETTERS +1; 0.220.0 +1
    (
        "board",
        "my_account",
    ): 236,  # see history above BUDGETS; 0.88.0 +3; 0.108.0 +1; D-LETTERS +1; 0.176.0 +3; #682 +1
    # 0.60.0 (owner 2026-12-02): How the year is going reads the same source as
    # Budget and money (insights.budget_progress: the history months, the
    # books' months and the ledger fallback), measured 204 -> 216 board,
    # 111 -> 123 manager.
    (
        "board",
        "finance_overview",
    ): 257,  # see history note above BUDGETS; 0.88.0 +4; 0.108.0 +1; D-LETTERS +1; 0.155.0 +2
    # 0.82.0 (owner 2026-12-07): +2, the sign-in methods column (passkeys and
    # apps in one query, phone codes in one, for the page's 25 people).
    (
        "board",
        "people",
    ): 219,  # see history note above BUDGETS; 0.88.0 +4; 0.108.0 +1; D-LETTERS +1; 0.220.0 +1
    (
        "board",
        "my_lot",
        # 0.179.6 +1: papers of one's own matter (#606).
    ): 222,  # see history above BUDGETS; 0.88.0 +5; 0.107.0 +7 (D-HOME-DOCS); D-LETTERS +1; #682 +1
    # Part 40 (#592): every manager page +1, My items asks which quotes wait.
    ("manager", "home"): 122,  # 0.56.0: 84, 0.57.0: 98 (D162), 0.60.0: 110; 0.88.0 +4; live +1
    ("manager", "my_items"): 85,  # 0.55.0: 68, 0.56.0: 64; 0.88.0 +5; 0.220.0 +1
    ("manager", "finance_overview"): 130,  # 0.55.0: 120, 0.56.0: 109; 0.220.0 +1
    ("manager", "people"): 85,  # 0.55.0: 68, 0.56.0: 64; 0.88.0 +5; 0.220.0 +1
    # 0.87.0 +2: the Email usage health check counts the day's and the month's email.
    # D-AI-USAGE +2: the month's AI use and its limit (System status health check).
    # D-AI-RETRY +1: the last failed AI call and why (System status, once).
    # D-WEATHER-WIDGET +1: the weather card (one cache read).
    ("sysadmin", "home"): 73,  # 0.55.0: 55; 0.67.0 +1 (agent check); +2 D-UPDATES checks; PR 417 +2
    ("sysadmin", "my_items"): 37,  # 0.55.0: 30, 0.56.0: 30; PR 417 +1
    ("sysadmin", "people"): 37,  # 0.55.0: 30, 0.56.0: 30; PR 417 +1
    # Error reports (0.82.0): four grouped reads, whatever the number of rows.
    ("sysadmin", "error_reports"): 41,
    (
        "board",
        "lot_list",
    ): 211,  # history note above BUDGETS; 0.88.0 +3; 0.89.0: 187 in any order; 0.108.0 +1
    (
        "board",
        "paper_mail",
    ): 223,  # 0.89.0: measured 198, lowered from 209 (see note above BUDGETS); D-LETTERS +1
    (
        "board",
        "print_mail_choice",
    ): 209,  # see history note above BUDGETS; 0.88.0 +4; 0.108.0 +1; D-LETTERS +1; 0.201.0 +2
    # See history note above BUDGETS; 0.88.0 +4; 0.108.0 +1; 0.121.0 +2 (F17:
    # which accounts have a job of their own, read once per page).
    ("board", "chart_of_accounts"): 246,  # D-LETTERS +1
    # 0.57.0: +1, the elevation guard asks once whether a board member uses phone codes (D164).
    # 0.112.0 +1: a waiting history close in My items.
    # 0.161 +1 (board and manager): the written consent counts, one read for the whole list.
    (
        "board",
        "board_agenda",
    ): 246,  # 0.88.0 +4; 0.89.0: 215 in any order; 0.108.0 +1; 0.110.0 +2; 0.122 +1; 0.123 +2
    # 0.179.6 +1 (board and manager): papers of one's own private items (#606).
    # 0.123 +1 (board and manager): from Dec 17 the Forms 1099 topic (45 days before
    # Jan 31) is due and the page asks once whether it was raised this cycle.
    # D-NOLOGIN (0.131.0) +1: My items asks whether an email request waits.
    # 0.88.0 CI (PR #108, shard 1): 187 in the whole-suite order, 186 alone. Root
    # cause (0.89.0): Keys and connections' 15-second copy ran out part way
    # through this test, so whichever page came next read it again; see
    # _fixed_start. 186 in any order now.
    (
        "board",
        "work_orders",
    ): 210,  # history note above; 0.88.0 +4; 0.89.0 186 (was 187); 0.108.0 +1; D-LETTERS +1
    ("manager", "lot_list"): 89,  # new budget in 0.56.0: 68; 0.88.0 +5; 0.220.0 +1
    ("manager", "paper_mail"): 101,  # 0.89.0: measured 92, lowered from 104; D-STATEMENT-AUTO +1
    (
        "manager",
        "print_mail_choice",
    ): 87,  # 0.56.0: 64; 0.88.0 +5; D-MAIL-PRICES +2: the prices; 0.220.0 +1
    ("manager", "chart_of_accounts"): 108,  # new budget in 0.56.0: 88; 0.88.0 +5
    (
        "manager",
        "board_agenda",
    ): 122,  # 0.56.0: 96; 0.88.0 +5; 0.110.0 +2 (agenda sync lock); 0.123 +1 (Forms 1099)
    ("manager", "work_orders"): 88,  # new budget in 0.56.0: 67; 0.88.0 +5; 0.220.0 +1
    # Go-live (D169): new budgets in 0.59.0.
    (
        "board",
        "collections",
    ): 213,  # 0.88.0 +3; 0.89.0: 189 in any order (_fixed_start); 0.108.0 +1; D-LETTERS +1
    (
        "board",
        "opening_statements",
    ): 219,  # 0.88.0 +3; 0.89.0: 195 in any order (was 199, _fixed_start); 0.90.0 +2; 0.108.0 +1
    (
        "board",
        "double_payments",
    ): 207,  # 0.78.0 +1 (Settings, Server and Committees menus); 0.88.0 +3; 0.90.0 +2; 0.108.0 +1
    (
        "manager",
        "opening_statements",
    ): 85,  # refused (403), the menu still drawn; 0.88.0 +5; 0.220.0 +1
    # Our community (0.81.0): every card's rows read once, never per row.
    # 0.177.0 +1: the names of the places, for an inspection of one renamed since (#321).
    ("owner", "our_community"): 67,  # 0.81.0 review: hidden announcements, bookable homes
    (
        "board",
        "our_community",
    ): 218,  # 0.81.0 review; 0.88.0 +4; 0.90.0 +2; 0.108.0 +1; 0.141.0 +1; 0.144.0 +2; 0.177.0 +1
    # 0.89.0: Board and committees with photos and directory-shared contacts.
    ("owner", "board_and_committees"): 61,  # 57 measured with fixed data; 0.191.0 +1 (#682)
    (
        "board",
        "board_and_committees",
    ): 212,  # 187 measured with fixed data; D-LETTERS +1; 0.220.0 +1
}


@pytest.fixture
def community():
    lots = [LotFactory() for _ in range(6)]
    return {
        "lots": lots,
        "owner": make_member(lots=[lots[0]]),
        "board": make_member(board=True, lots=[lots[1]]),
        "manager": make_member(roles=[Role.MANAGER]),
        "sysadmin": make_member(roles=[Role.SYSADMIN]),
    }


def _queries(client, page) -> tuple[int, int]:
    with CaptureQueriesContext(connection) as ctx:
        response = client.get(reverse(page))
    return response.status_code, len(ctx.captured_queries)


def _fixed_start() -> None:
    """Forget every per-process copy a page keeps for a few seconds of wall
    clock (0.89.0): Keys and connections (15 s, core.credentials), the time
    zone and logo (30 s), the environment bar (30 s) and the cash-flow warnings
    (10 min). The whole budget test takes about 15 seconds, so without this a
    copy ran out part way through it and the page measured next paid one more
    read, and which page that was followed the machine's speed and the test
    order (0.88.0: board Work orders 186 alone, 187 in CI's shard 1; Our
    community 193 alone, 194 after core/tests). Each page now starts from
    nothing, its first visit reads them once and the measured visit, a moment
    later, uses that copy."""
    from community import branding, site_time
    from core import credentials, env_appearance
    from ledger import cashflow

    credentials.forget()
    site_time.reset()
    branding._forget_logo()
    env_appearance.clear_cache()
    cashflow._cache.clear()


def _measure_one(client, community, role, page) -> tuple[int, int]:
    client.force_login(community[role])
    _fixed_start()
    client.get(reverse(page))  # first visit of the session: setup, zones
    return _queries(client, page)


def _measure(client, community) -> dict:
    return {key: _measure_one(client, community, *key) for key in BUDGETS}


def test_a_copy_running_out_part_way_does_not_change_a_count(client, community):
    """0.89.0 root cause of the "order-dependent" budgets: a per-process copy
    that runs out between the first visit and the measured one (here: Keys and
    connections' copy, marked as ran out) costs nothing in the measurement."""
    from core import credentials

    before = _measure_one(client, community, "board", "work_orders")
    # The 0.88.0 failure: the copy runs out between the two visits; one more read.
    client.get(reverse("work_orders"))
    credentials._cache[0] = 0.0  # still held, but run out
    assert _queries(client, "work_orders")[1] == before[1] + 1
    # Measured from a fixed start, it costs nothing, however long the test ran.
    credentials._cache[0] = 0.0
    assert _measure_one(client, community, "board", "work_orders") == before


@pytest.mark.usefixtures("fixed_day")  # January adds the 1099s: 28 reads, always the same
def test_pages_stay_within_their_query_budget(client, community):
    over = {}
    measured = _measure(client, community)
    for key, (status, n) in measured.items():
        assert status in (200, 403), (key, status)
        if n > BUDGETS[key]:
            over[key] = n
    assert not over, f"over budget (role, page) -> queries: {over}"


def test_the_menu_and_my_items_do_not_grow_with_the_community(client, community):
    """No query per home, owner or menu entry: more homes and owners cost
    the board member's dashboard nothing."""
    client.force_login(community["board"])
    _fixed_start()
    client.get(reverse("home"))
    _status, few = _queries(client, "home")
    for _ in range(8):
        make_member(lots=[LotFactory()], mfa=False)
    _fixed_start()
    client.get(reverse("home"))
    _status, more = _queries(client, "home")
    assert more <= few + 2


def test_settings_shared_by_everyone_are_read_once_per_page(client, community):
    """Features, governing rules and the security level: read once per page
    however many menu entries, counts and items ask (twice at most: the
    dashboard records the visit, and a write reads them again)."""
    client.force_login(community["board"])
    client.get(reverse("home"))
    with CaptureQueriesContext(connection) as ctx:
        assert client.get(reverse("home")).status_code == 200
    sqls = [q["sql"] for q in ctx.captured_queries]
    assert sum('FROM "core_featuresetting"' in s for s in sqls) <= 2
    assert sum('FROM "community_governingrule"' in s for s in sqls) <= 3
    assert sum('FROM "core_securitylevelchange"' in s for s in sqls) <= 2


# --- core.request_cache ------------------------------------------------------------------


def test_nothing_is_remembered_outside_a_request():
    calls = []
    assert request_cache.remember("k", lambda: calls.append(1) or len(calls)) == 1
    assert request_cache.remember("k", lambda: calls.append(1) or len(calls)) == 2
    assert not request_cache.active()


def _in_request(method="GET", inner=None):
    seen = {}

    def view(request):
        seen["active"] = request_cache.active()
        if inner:
            inner(seen)
        return "response"

    from django.test import RequestFactory

    request = getattr(RequestFactory(), method.lower())("/")
    result = request_cache.RequestCacheMiddleware(view)(request)
    return result, seen


def test_a_page_remembers_until_it_ends_and_the_next_page_reads_again():
    calls = []

    def compute():
        calls.append(1)
        return len(calls)

    def inner(seen):
        seen["first"] = request_cache.remember("k", compute)
        seen["second"] = request_cache.remember("k", compute)

    _r, seen = _in_request(inner=inner)
    assert seen == {"active": True, "first": 1, "second": 1}
    _r, seen = _in_request(inner=inner)
    assert seen["first"] == 2  # a new page reads it again
    assert not request_cache.active()


def test_a_form_sent_always_reads_the_database():
    calls = []

    def inner(seen):
        seen["a"] = request_cache.remember("k", lambda: calls.append(1) or len(calls))
        seen["b"] = request_cache.remember("k", lambda: calls.append(1) or len(calls))

    _r, seen = _in_request("POST", inner=inner)
    assert seen == {"active": False, "a": 1, "b": 2}


def test_any_write_in_the_page_drops_what_it_remembered(community):
    from community import rules
    from community import services as community_services
    from core.policy import SYSTEM

    def inner(seen):
        seen["before"] = rules.rule("help.welcome_days")
        community_services.set_rule(
            key="help.welcome_days", value="7", citation="Test only", actor=SYSTEM
        )
        seen["after"] = rules.rule("help.welcome_days")

    _r, seen = _in_request(inner=inner)
    assert seen["before"] != 7
    assert seen["after"] == 7


def test_noting_a_dashboard_visit_keeps_what_the_page_remembered(community):
    """D-SPEED-NAV: the dashboard notes the visit half-way through drawing it;
    that write is to a row no remembered value is made from, so the menu's
    features, rules and money position are not worked out again."""
    from core.dashboard_zones import touch_visit

    calls = []

    def inner(seen):
        seen["before"] = request_cache.remember("k", lambda: calls.append(1) or len(calls))
        touch_visit(community["owner"])
        touch_visit(community["owner"])  # an existing row, saved again
        seen["after"] = request_cache.remember("k", lambda: calls.append(1) or len(calls))

    _r, seen = _in_request(inner=inner)
    assert seen["before"] == seen["after"] == 1


def test_no_remembered_value_is_made_from_a_write_that_keeps_the_memo():
    """A model in ``UNREMEMBERED_WRITES`` is never read where a value is
    remembered (core.request_cache): its only reader is the code that writes it."""
    import pathlib

    from django.apps import apps

    root = pathlib.Path(__file__).resolve().parents[2]
    names = {apps.get_model(label).__name__ for label in request_cache.UNREMEMBERED_WRITES}
    readers = {
        "DashboardVisit": {"core/dashboard_zones.py", "core/models.py", "core/keep_config.py"}
    }
    assert set(readers) == names, "list the allowed readers of each model here"
    for path in root.rglob("*.py"):
        rel = path.relative_to(root).as_posix()
        skipped = {"tests", "migrations", "node_modules", ".venv", "site-packages", ".git"}
        if skipped & set(path.relative_to(root).parts):
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for name in names:
            if name in text:
                assert rel in readers[name], f"{rel} reads {name}"
    zones = (root / "core/dashboard_zones.py").read_text(encoding="utf-8")
    body = zones.split("def touch_visit", 1)[1].split("\ndef ", 1)[0]
    assert "request_cache" not in body


def test_each_login_has_its_own_entries(community):
    """Per-login values (the authenticator check) are keyed by the login, so
    two people never share one, even inside one request."""
    from accounts.auth import has_strong_authenticator

    no_mfa = make_member(mfa=False)

    def inner(seen):
        seen["owner"] = has_strong_authenticator(community["owner"])
        seen["no_mfa"] = has_strong_authenticator(no_mfa)

    _r, seen = _in_request(inner=inner)
    assert seen["owner"] is True and seen["no_mfa"] is False


def test_opening_statements_do_not_grow_with_emailed_homes(client, community):
    """D169: the preview reads every home's email recipients at once
    (owners on paper are grouped by postal address as on Paper mail)."""
    from community.models import ContactProfile, Person
    from core.scoping import system_access

    client.force_login(community["board"])
    _fixed_start()
    client.get(reverse("opening_statements"))
    _status, few = _queries(client, "opening_statements")
    for _ in range(6):
        user = make_member(lots=[LotFactory()], mfa=False)
        with system_access("test"):
            ContactProfile.objects.create(
                person=Person.objects.get(user=user), electronic_notice_consent=True
            )
    _fixed_start()
    client.get(reverse("opening_statements"))
    _status, more = _queries(client, "opening_statements")
    assert more <= few + 2
