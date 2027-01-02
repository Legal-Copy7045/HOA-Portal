"""D200 (owner 2026-12-10, 0.90.0): the Inbox's one row of views, one
toolbar and one list.

Each view's rows and counts per role (board, manager, auditor, ARC
reviewer; owners never), cross-scope items never counted or listed, counts in
a fixed number of queries, the old ``?f=`` and ``?tab=`` addresses
redirected, Sort and Show as GET parameters that keep the view, the rows'
columns, the phone's View select, and the sidebar count matching "Needs
reply". Fictional data only."""

from __future__ import annotations

import datetime
import itertools
import re

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from comms import inbox_list, inbox_speed
from comms.models import (
    InboundAttachment,
    InboundEmail,
    InboundEmailPerson,
    InboxAuth,
    InboxHold,
    InboxState,
    InboxTopicAddress,
    InboxTopicKind,
)
from community.models import Person, Role
from community.tests.factories import LotFactory, make_member
from core import my_items
from core.models import FeatureSetting
from core.scoping import system_access
from governance import services as governance
from operations import services as operations

pytestmark = pytest.mark.django_db
_n = itertools.count(1)


def _feature(key: str, on: bool) -> None:
    FeatureSetting.objects.update_or_create(key=key, defaults={"enabled": on})


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


@pytest.fixture
def world():
    _feature("inbox", True)
    _feature("records_requests", True)
    lot_a = LotFactory(street_address="10 Sample Lane")
    lot_b = LotFactory(street_address="20 Pretend Court")
    owner_a = make_member(lots=[lot_a], email="robin@owners.example")
    owner_b = make_member(lots=[lot_b], email="jamie@owners.example")
    board = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    auditor = make_member(roles=[Role.AUDITOR])
    arc = make_member(roles=[Role.ARC_REVIEWER])
    with system_access("t"):
        arc_topic = InboxTopicAddress.objects.create(
            local_part="arc", kind=InboxTopicKind.ARC, arc_reviewers_see=True
        )
    return {
        "lot_a": lot_a,
        "lot_b": lot_b,
        "owner_a": owner_a,
        "owner_b": owner_b,
        "board": board,
        "manager": manager,
        "auditor": auditor,
        "arc": arc,
        "arc_topic": arc_topic,
        "person_a": _person(owner_a),
    }


def mail(
    *,
    sender="stranger@else.example",
    people=(),
    subject="A question",
    topic=None,
    hold=InboxHold.OTHER,
    auth=InboxAuth.CHECKED,
    sender_hash=None,
    state=InboxState.INBOX,
    imported_at=None,
    noise="",
):
    n = next(_n)
    with system_access("t"):
        email = InboundEmail.objects.create(
            dedupe=f"v90-{n}",
            message_id=f"<v90-{n}@x>",
            sender_address=sender,
            sender_name="Someone",
            sender_hash=sender_hash or f"v90h{n}",
            to_address="board@oakcreek.example",
            topic=topic,
            topic_kind=topic.kind if topic else "",
            subject=subject,
            text="Please look at the drain by my driveway.",
            received_at=timezone.now(),
            auth=auth,
            state=state,
            hold=hold,
            noise=noise,
            **({"imported_at": imported_at} if imported_at is not None else {}),
        )
        for p in people:
            InboundEmailPerson.objects.create(email=email, person=p)
    return email


def attach(email):
    with system_access("t"):
        InboundAttachment.objects.create(
            email=email,
            original_filename="invoice.pdf",
            content_type="application/pdf",
            size=10,
            sha256="0" * 64,
            scan_result="clean",
        )


def question(world, owner="owner_a", lot="lot_a", subject="Streetlight out"):
    return operations.submit_request(
        lot=world[lot],
        request_type="maintenance",
        subject=subject,
        description="The light by the pond is out.",
        actor=world[owner],
    )


def vendor(email="office@greenway.example", services="Landscaping"):
    from operations.models import Vendor

    with system_access("t"):
        return Vendor.objects.create(
            name="Greenway Lawn Co. (demo)", email=email, services=services
        )


def page(client, user, **params):
    client.force_login(user)
    return client.get(reverse("inbox"), params)


def rows(response) -> list[str]:
    return re.findall(r'data-testid="row-([a-z]+-\d+)"', response.content.decode())


@pytest.fixture
def full(world):
    """One of everything: two owners' questions, an owner's email, a
    vendor's, an unknown sender's, a held reply, an ARC topic email and a
    records request."""
    vendor()
    world["q_a"] = question(world)
    world["q_b"] = question(world, owner="owner_b", lot="lot_b", subject="Pool gate")
    world["e_owner"] = mail(sender="robin@owners.example", people=[world["person_a"]])
    world["e_vendor"] = mail(sender="office@greenway.example", subject="Invoice 2207")
    world["e_unknown"] = mail(sender="newcomer@else.example", subject="Moving in")
    world["e_held"] = mail(
        sender="jamie@owners.example",
        people=[_person(world["owner_b"])],
        subject="Re: fence",
        hold=InboxHold.NOT_CHECKED,
        auth=InboxAuth.NOT_CHECKED,
    )
    world["e_arc"] = mail(
        topic=world["arc_topic"],
        sender="robin@owners.example",
        people=[world["person_a"]],
        subject="My fence plans",
        hold=InboxHold.TOPIC,
    )
    world["records"] = governance.submit_records_request(
        description="The 2025 minutes", actor=world["owner_a"]
    )
    return world


# --- The page: title, intro, views, toolbar ---------------------------------------------------


def test_title_intro_views_and_more_menu(client, full):
    html = page(client, full["board"]).content.decode()
    assert "<h1>Inbox</h1>" in html
    assert inbox_list.INTRO in html
    for key in inbox_list.MAIN:
        assert f'data-testid="inbox-view-{key}"' in html, key
    # Needs reply is current by default, with aria-current.
    assert re.search(r'aria-current="page"[^>]*data-testid="inbox-view-needs"', html)
    more = html.split('data-testid="inbox-more"', 1)[1].split("</details>", 1)[0]
    for key, label in (
        ("held", "Held replies"),
        ("unsorted", "Not yet sorted"),
        ("filed", "Filed"),
        ("junk", "Junk"),
        ("all", "Everything"),
    ):
        assert f'data-testid="inbox-view-{key}"' in more and label in more, key
    assert "<summary" in more  # a details element: keyboard reachable without a script
    assert inbox_list.FOOTNOTE.replace("“", "&ldquo;")[:20] in html or "Counts show" in html


def test_the_old_filter_rows_and_menus_are_gone(client, full):
    html = page(client, full["board"]).content.decode()
    for old in (
        'data-testid="inbox-filters"',
        'data-testid="inbox-tabs"',
        "Email folders:",
        'data-testid="inbox-order"',
        "Vendors and other",
        "Unmatched senders",
    ):
        assert old not in html, old


@pytest.mark.parametrize("view", list(inbox_list.MAIN) + list(inbox_list.MORE) + ["t-arc"])
def test_every_view_opens_and_keeps_itself_in_the_toolbar(client, full, view):
    response = page(client, full["board"], view=view)
    assert response.status_code == 200
    html = response.content.decode()
    form = html.split('data-testid="inbox-toolbar"', 1)[1].split("</form>", 1)[0]
    assert 'method="get"' in html.split('data-testid="inbox-toolbar"', 1)[0][-200:]
    # The phone's View select carries the view, so search, Sort and Show keep it.
    assert re.search(rf'<option value="{view}" selected>', form)
    assert 'name="q"' in form and 'name="sort"' in form and 'name="show"' in form


# --- What each view holds, per role ----------------------------------------------------------


def test_board_views_hold_the_right_rows(client, full):
    w, board = full, full["board"]
    needs = set(rows(page(client, board)))
    assert {
        f"request-{w['q_a'].pk}",
        f"request-{w['q_b'].pk}",
        f"email-{w['e_owner'].pk}",
        f"email-{w['e_vendor'].pk}",
        f"email-{w['e_unknown'].pk}",
    } <= needs
    assert f"records-{w['records'].pk}" not in needs
    assert set(rows(page(client, board, view="vendors"))) == {f"email-{w['e_vendor'].pk}"}
    unknown = set(rows(page(client, board, view="unknown")))
    assert f"email-{w['e_unknown'].pk}" in unknown and f"email-{w['e_owner'].pk}" not in unknown
    assert rows(page(client, board, view="records")) == [f"records-{w['records'].pk}"]
    assert rows(page(client, board, view="held")) == [f"email-{w['e_held'].pk}"]
    assert f"email-{w['e_unknown'].pk}" in rows(page(client, board, view="unsorted"))
    assert rows(page(client, board, view="t-arc")) == [f"email-{w['e_arc'].pk}"]
    everything = set(rows(page(client, board, view="all")))
    assert f"email-{w['e_arc'].pk}" in everything and f"email-{w['e_held'].pk}" in everything


def test_board_counts_show_what_waits(rf, full):
    request = rf.get("/")
    n = inbox_list.counts(full["board"], request)
    # 2 questions + 5 waiting conversations (owner, vendor, unknown, held, ARC).
    assert n["needs"] == 7
    # The two questions and three owners' emails (Robin's, Jamie's held reply, the ARC one).
    assert n["owners"] == 2 + 3
    assert n["vendors"] == 1
    assert n["unknown"] == 1
    assert n["unsorted"] == 3  # Other email: Robin's, the vendor's and the unknown sender's
    assert n["records"] == 1
    assert n["held"] == 1 and n["t-arc"] == 1
    assert "filed" not in n and "all" not in n  # no totals


def test_manager_sees_what_the_board_sees(rf, full):
    board = inbox_list.counts(full["board"], rf.get("/"))
    manager = inbox_list.counts(full["manager"], rf.get("/"))
    for key in ("needs", "owners", "vendors", "unknown", "records", "held", "unsorted"):
        assert manager[key] == board[key], key


def test_auditor_reads_email_views_without_questions_or_records(client, rf, full):
    w = full
    n = inbox_list.counts(w["auditor"], rf.get("/"))
    assert n["records"] == 0
    response = page(client, w["auditor"])
    listed = set(rows(response))
    assert f"request-{w['q_a'].pk}" not in listed  # no request.manage
    assert f"email-{w['e_owner'].pk}" in listed
    html = response.content.decode()
    assert 'data-testid="inbox-view-records"' not in html
    assert 'data-testid="inbox-select-all"' not in html  # reads, never files


def test_arc_reviewer_counts_and_lists_only_arc_email(client, rf, full):
    w = full
    response = page(client, w["arc"])
    assert rows(response) == [f"email-{w['e_arc'].pk}"]
    html = response.content.decode()
    assert 'data-testid="inbox-view-needs"' not in html
    assert 'data-testid="inbox-view-t-arc"' in html
    views = {v.key: v for v in inbox_list.views(w["arc"], rf.get("/"))}
    assert set(views) == {"t-arc"} and views["t-arc"].count == 1
    # Asking for another view never widens it.
    for view in ("needs", "owners", "unknown", "records"):
        assert rows(page(client, w["arc"], view=view)) == [f"email-{w['e_arc'].pk}"], view
    for view in ("held", "unsorted", "filed", "junk", "all"):
        assert page(client, w["arc"], view=view).status_code == 404, view


def test_owners_reach_no_view(client, full):
    for view in [*inbox_list.MAIN, *inbox_list.MORE, "t-arc"]:
        assert page(client, full["owner_a"], view=view).status_code == 403, view


def test_cross_scope_mail_is_never_counted_or_listed(client, rf, full):
    """An ARC reviewer's counts and rows come from their own scope: the
    board's other email adds nothing, however much there is."""
    w = full
    before = inbox_list.views(w["arc"], rf.get("/"))
    for i in range(3):
        mail(sender=f"other{i}@else.example", subject=f"Board only {i}")
    after = inbox_list.views(w["arc"], rf.get("/"))
    assert [(v.key, v.count) for v in before] == [(v.key, v.count) for v in after]
    html = page(client, w["arc"]).content.decode()
    assert "Board only" not in html


# --- Counts in a fixed number of queries --------------------------------------------------------


def _count_queries(user, rf) -> int:
    with CaptureQueriesContext(connection) as ctx:
        inbox_list.counts(user, rf.get("/"))
    return len(ctx.captured_queries)


def test_counts_take_a_fixed_number_of_queries(rf, full):
    board = full["board"]
    _count_queries(board, rf)  # the first call also reads settings and roles once
    one = _count_queries(board, rf)
    for i in range(5):
        question(full, subject=f"More {i}")
        mail(sender=f"more{i}@else.example", subject=f"More mail {i}")
        mail(sender="robin@owners.example", people=[full["person_a"]], subject=f"Owner {i}")
        governance.submit_records_request(description=f"Minutes {i}", actor=full["owner_b"])
    assert _count_queries(board, rf) == one
    assert one <= 30  # the budget: a handful per kind, never per row


def test_page_queries_do_not_grow_with_rows(client, full):
    board = full["board"]
    client.force_login(board)

    def measure() -> int:
        # The first showing of a new email also stores its phishing check
        # (0.77.0; the reader does that at import), so each count is the second.
        client.get(reverse("inbox"))
        with CaptureQueriesContext(connection) as ctx:
            client.get(reverse("inbox"))
        return len(ctx.captured_queries)

    first = measure()
    for i in range(6):
        mail(sender=f"grow{i}@else.example", subject=f"Grow {i}")
        mail(sender="office@greenway.example", subject=f"Invoice {i}")
    # Email rows are read in batches: never a query per row.
    assert measure() == first


def test_counts_are_kept_on_the_request(rf, full):
    request = rf.get("/")
    inbox_list.counts(full["board"], request)
    with CaptureQueriesContext(connection) as ctx:
        inbox_list.counts(full["board"], request)
    assert not ctx.captured_queries


# --- The sidebar count matches Needs reply ------------------------------------------------------


@pytest.mark.parametrize("role", ["board", "manager"])
def test_sidebar_count_is_needs_reply(rf, full, role):
    user = full[role]
    needs = inbox_list.counts(user, rf.get("/"))["needs"]
    assert my_items.nav_counts(user)["inbox"] == needs == 7


def test_auditor_sidebar_counts_nothing(full):
    # The auditor reads the Inbox but answers nothing.
    assert my_items.nav_counts(full["auditor"]).get("inbox", 0) == 0


# --- Old addresses -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ({"f": "needs"}, "?view=needs"),
        ({"f": "mine"}, "?view=mine"),
        ({"f": "owners", "closed": "1"}, "?view=owners&closed=1"),
        ({"f": "vendors"}, "?view=vendors"),
        ({"f": "unmatched", "q": "drain"}, "?view=unknown&q=drain"),
        ({"f": "records"}, "?view=records"),
        ({"tab": "held", "group": "0"}, "?view=held&group=0"),
        ({"tab": "other", "sort": "newest"}, "?view=unsorted&sort=newest"),
        ({"tab": "filed", "tag": "none"}, "?view=filed&tag=none"),
        ({"tab": "filed", "show": "bulk"}, "?view=junk"),
        ({"tab": "snoozed"}, "?view=snoozed"),
        ({"tab": "t-arc", "page": "2"}, "?view=t-arc&page=2"),
    ],
)
def test_old_addresses_redirect_to_the_view(client, full, old, new):
    client.force_login(full["board"])
    response = client.get(reverse("inbox"), old)
    assert response.status_code == 302
    assert response["Location"] == reverse("inbox") + new
    assert client.get(response["Location"]).status_code == 200


def test_old_addresses_are_refused_before_redirecting(client, full):
    client.force_login(full["owner_a"])
    assert client.get(reverse("inbox"), {"tab": "held"}).status_code == 403
    assert client.get(reverse("inbox"), {"f": "records"}).status_code == 403


# --- Sort and Show --------------------------------------------------------------------------------


def test_sort_oldest_newest_and_due(client, world):
    now = timezone.now()
    old = mail(
        sender="a@else.example", subject="Old one", imported_at=now - datetime.timedelta(days=5)
    )
    new = mail(
        sender="b@else.example", subject="New one", imported_at=now - datetime.timedelta(hours=2)
    )
    board = world["board"]
    assert rows(page(client, board, view="unknown")) == [f"email-{old.pk}", f"email-{new.pk}"]
    assert rows(page(client, board, view="unknown", sort="newest"))[0] == f"email-{new.pk}"
    assert rows(page(client, board, view="unknown", sort="due"))[0] == f"email-{old.pk}"
    # An unknown sort falls back to the view's default; the toolbar says which.
    html = page(client, board, view="unknown", sort="sideways").content.decode()
    assert '<option value="oldest" selected>' in html
    assert '<option value="due" selected>' in page(client, board, view="records").content.decode()


# --- The last sort chosen (D-INBOX-SORT) ----------------------------------------------------------


def toolbar(client, user, html: str, **changes):
    """Send the toolbar as a browser does: every field of the page, with what was changed."""
    form = html[html.index('data-testid="inbox-toolbar"') :].split("</form>")[0]
    fields = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', form))
    for name, options in re.findall(r'<select[^>]* name="(\w+)".*?>(.*?)</select>', form, re.S):
        fields[name] = re.search(r'<option value="([^"]*)" selected', options)[1]
    client.force_login(user)
    return client.get(reverse("inbox"), {**fields, **changes}, follow=True)


def shown(response) -> str:
    html = response.content.decode().split('name="sort"')[1]
    return re.search(r'<option value="(\w+)" selected', html)[1]


@pytest.fixture
def two_waiting(world):
    now = timezone.now()
    return [
        f"email-{mail(sender=f'{n}@else.example', subject=n, imported_at=now - ago).pk}"
        for n, ago in (("old", datetime.timedelta(days=5)), ("new", datetime.timedelta(hours=2)))
    ]


def test_the_last_sort_is_kept_for_this_login_on_every_device(client, world, two_waiting):
    board = world["board"]
    html = page(client, board, view="unknown").content.decode()
    response = toolbar(client, board, html, sort="newest")
    # The address is clean afterwards: Back never saves an old choice again.
    assert response.redirect_chain == [(reverse("inbox") + "?view=unknown", 302)]
    assert rows(response) == two_waiting[::-1]
    board.refresh_from_db()
    assert board.inbox_sort == "newest"
    other_device = Client()
    for view in ("needs", "unknown", "unsorted", "records", "filed"):
        assert shown(page(other_device, board, view=view)) == "newest", view
    assert rows(page(other_device, board, view="unknown")) == two_waiting[::-1]
    # Changed back: the next one is kept in its place.
    html = page(client, board, view="unknown").content.decode()
    assert rows(toolbar(client, board, html, sort="oldest")) == two_waiting
    assert rows(page(other_device, board, view="unknown")) == two_waiting


def test_one_persons_sort_never_changes_anothers(client, world, two_waiting):
    html = page(client, world["board"], view="unknown").content.decode()
    toolbar(client, world["board"], html, sort="newest")
    world["manager"].refresh_from_db()
    assert world["manager"].inbox_sort == ""
    assert rows(page(client, world["manager"], view="unknown")) == two_waiting
    # Someone who can't open the Inbox saves nothing there.
    client.force_login(world["owner_a"])
    asked = {"sort": "newest", "sort_was": "oldest"}
    assert client.get(reverse("inbox"), asked).status_code == 403
    world["owner_a"].refresh_from_db()
    assert world["owner_a"].inbox_sort == ""


def test_searching_or_changing_the_view_is_not_choosing_a_sort(client, world, two_waiting):
    board = world["board"]
    records = page(client, board, view="records").content.decode()
    assert shown(toolbar(client, board, records, view="unknown")) == "oldest"  # not records' "due"
    html = page(client, board, view="unknown").content.decode()
    assert shown(toolbar(client, board, html, q="else")) == "oldest"
    # A link with a sort shows it once; a sort nobody offers is ignored.
    assert shown(page(client, board, view="unknown", sort="newest")) == "newest"
    page(client, board, view="unknown", sort="sideways", sort_was="oldest")
    board.refresh_from_db()
    assert board.inbox_sort == ""
    # A search on a page such a link opened keeps its order, and still saves nothing.
    html = page(client, board, view="unknown", sort="newest").content.decode()
    response = toolbar(client, board, html, q="else")
    assert shown(response) == "newest" and 'value="else"' in response.content.decode()
    board.refresh_from_db()
    assert board.inbox_sort == ""
    # Choosing another order there is a choice, also when it is the view's own.
    toolbar(client, board, html, sort="oldest")
    board.refresh_from_db()
    assert board.inbox_sort == "oldest"


def test_reply_due_soonest_leaves_lists_where_nothing_is_due(client, world):
    board = world["board"]
    html = page(client, board, view="needs").content.decode()
    assert shown(toolbar(client, board, html, sort="due")) == "due"
    assert shown(page(client, board, view="owners")) == "due"
    assert shown(page(client, board, view="owners", closed="1")) == "newest"
    filed = page(client, board, view="filed")
    assert shown(filed) == "newest"
    # Asked for there, it is shown this once.
    once = toolbar(client, board, filed.content.decode(), sort="due")
    assert shown(once) == "due"
    # And back again: kept, so the waiting views follow too.
    assert shown(toolbar(client, board, once.content.decode(), sort="newest")) == "newest"
    board.refresh_from_db()
    assert board.inbox_sort == "newest"


def test_show_assigned_unassigned_and_files(client, world):
    board = world["board"]
    claimed = mail(sender="a@else.example", subject="Claimed")
    free = mail(sender="b@else.example", subject="Free")
    with_file = mail(sender="c@else.example", subject="With a file")
    attach(with_file)
    inbox_speed.claim(claimed, board)
    for view in ("needs", "unsorted"):
        assigned = rows(page(client, board, view=view, show="assigned"))
        unassigned = rows(page(client, board, view=view, show="unassigned"))
        files = rows(page(client, board, view=view, show="files"))
        assert assigned == [f"email-{claimed.pk}"], view
        assert f"email-{free.pk}" in unassigned and f"email-{claimed.pk}" not in unassigned, view
        assert files == [f"email-{with_file.pk}"], view
    # Search, Sort and Show keep the view in the next page's links.
    html = page(client, board, view="unsorted", show="files", q="file").content.decode()
    assert '<option value="unsorted" selected>' in html


def test_search_by_home(client, world):
    owner_mail = mail(sender="robin@owners.example", people=[world["person_a"]], subject="Hello")
    mail(sender="x@else.example", subject="Unrelated")
    assert rows(page(client, world["board"], q="Sample Lane")) == [f"email-{owner_mail.pk}"]


# --- Rows ---------------------------------------------------------------------------------------


def test_rows_show_sender_role_home_vendor_type_and_unknown(client, full):
    w = full
    attach(w["e_vendor"])
    html = page(client, w["board"]).content.decode()
    assert re.search(rf'data-testid="role-email-{w["e_owner"].pk}">Owner · 10 Sample Lane<', html)
    assert re.search(rf'data-testid="role-email-{w["e_vendor"].pk}">Vendor · Landscaping<', html)
    assert re.search(rf'data-testid="role-email-{w["e_unknown"].pk}">Unknown sender<', html)
    match = re.search(rf'data-testid="match-{w["e_unknown"].pk}"', html)
    assert match and f"/board/inbox/{w['e_unknown'].pk}/#link-person-panel" in html
    assert re.search(rf'data-testid="files-email-{w["e_vendor"].pk}">.*?1 file<', html, re.S)
    assert re.search(
        rf'data-testid="assigned-email-{w["e_vendor"].pk}"><span class="muted">Not assigned', html
    )
    assert re.search(rf'data-testid="role-request-{w["q_a"].pk}">Owner · 10 Sample Lane<', html)
    records = page(client, w["board"], view="records").content.decode()
    assert f'data-testid="due-{w["records"].pk}">Records request · ' in records


def test_match_link_only_for_those_who_sort(client, full):
    html = page(client, full["auditor"], view="unknown").content.decode()
    assert f'data-testid="match-{full["e_unknown"].pk}"' not in html


def test_waiting_turns_red_after_three_days_without_a_setting(client, world):
    now = timezone.now()
    late = mail(sender="a@else.example", imported_at=now - datetime.timedelta(days=4))
    fresh = mail(sender="b@else.example", imported_at=now - datetime.timedelta(hours=5))
    html = page(client, world["board"], view="unknown").content.decode()
    assert re.search(rf'class="wait-late" data-testid="wait-email-{late.pk}">4 days<', html)
    assert f'data-testid="late-email-{late.pk}">Late: waiting 3 days or more<' in html
    assert re.search(rf'class="muted" data-testid="wait-email-{fresh.pk}">5 hours<', html)
    assert "after 3 days: no reply time is set" in html


def test_waiting_follows_the_reply_time_setting(monkeypatch, world):
    from comms import inbox_one

    monkeypatch.setattr(inbox_speed, "response_days", lambda: 10)
    now = timezone.now()
    row = inbox_one.Row(
        kind="email", pk=1, title="t", url="/", since=now - datetime.timedelta(days=4)
    )
    assert inbox_list.waiting_words(row, 10, now)["late"] is False
    row.since = now - datetime.timedelta(days=11)
    words = inbox_list.waiting_words(row, 10, now)
    assert words["late"] and words["why"] == "past the 10-day reply time"


def test_records_badge_words():
    today = datetime.date(2026, 12, 7)  # a Monday
    assert inbox_list.records_badge(1, datetime.date(2026, 12, 11), today) == (
        "1 due Fri",
        "neutral",
    )
    assert inbox_list.records_badge(2, datetime.date(2026, 12, 9), today) == (
        "2 due Wed",
        "warning",
    )
    assert inbox_list.records_badge(1, today, today) == ("1 due today", "danger")
    assert inbox_list.records_badge(1, datetime.date(2026, 12, 1), today)[0] == "1, past due"
    assert inbox_list.records_badge(1, datetime.date(2026, 12, 30), today)[0] == "1 due Dec 30"
    assert inbox_list.records_badge(3, None, today)[0] == "3"


def test_bulk_checkboxes_stay_where_bulk_filing_exists(client, full):
    folder = page(client, full["board"], view="unsorted").content.decode()
    assert 'data-testid="inbox-select-all"' in folder and 'data-testid="inbox-file-under"' in folder
    # The conversation views never had bulk actions.
    assert 'data-testid="inbox-select-all"' not in page(client, full["board"]).content.decode()


def test_paging_shows_how_many_and_show_more(client, world, monkeypatch):
    from comms import inbox_ui

    monkeypatch.setattr(inbox_ui, "PAGE_SIZE", 2)
    for i in range(3):
        mail(sender=f"p{i}@else.example", subject=f"Paged {i}")
    html = page(client, world["board"], view="unknown", show="unassigned").content.decode()
    assert "Showing 1\u20132 of 3" in html
    more = re.search(r'href="([^"]+)" data-testid="inbox-show-more"', html).group(1)
    assert "view=unknown" in more and "show=unassigned" in more and "page=2" in more


# --- Phone --------------------------------------------------------------------------------------


def test_phone_view_select_lists_every_view_with_counts(client, full):
    html = page(client, full["board"]).content.decode()
    select = html.split('data-testid="inbox-view-select"', 1)[1].split("</select>", 1)[0]
    assert re.search(r'<option value="needs" selected>Needs reply \(7\)</option>', select)
    assert re.search(r'<option value="records">Records requests \(1[^)]*\)</option>', select)
    for key in inbox_list.MORE:
        assert f'<option value="{key}"' in select, key


# --- The hold's words match the views (D200, coordinator 2026-12-10) ------------------------


def test_hold_label_reads_not_yet_sorted_without_a_migration(world):
    from comms import inbox_ui

    other = mail(subject="Typo address")
    held = mail(hold=InboxHold.NOT_CHECKED, auth=InboxAuth.NOT_CHECKED, subject="Re: x")
    assert inbox_ui.hold_label(other) == "Not yet sorted"
    assert inbox_ui.hold_label(held) == held.get_hold_display()  # the others unchanged
    assert InboxHold.OTHER.label == "Other email"  # the stored choice is untouched


def test_email_page_says_not_yet_sorted(client, world):
    other = mail(subject="Typo address")
    client.force_login(world["board"])
    html = client.get(reverse("inbox_email", args=[other.pk])).content.decode()
    assert 'data-testid="hold">Why it waits: Not yet sorted.<' in html
    assert "Other email" not in html.split("<main", 1)[-1]


# --- 0.125.1 (2026-12-17 full check SEC-001): an inbox file opened is audited and sandboxed ---


def test_an_inbox_file_download_is_audited_private_and_sandboxed(client, world):
    from django.core.files.base import ContentFile

    from audit.models import AuditEvent

    email = mail()
    with system_access("t"):
        att = InboundAttachment(
            email=email,
            original_filename="invoice.pdf",
            content_type="application/pdf",
            size=9,
            sha256="0" * 64,
            scan_result="clean",
        )
        att.file.save("invoice.pdf", ContentFile(b"%PDF-1.4\n"), save=False)
        att.save()
    client.force_login(world["board"])
    response = client.get(reverse("inbox_attachment", kwargs={"pk": email.pk, "file_id": att.pk}))
    assert response.status_code == 200
    assert b"".join(response.streaming_content) == b"%PDF-1.4\n"
    assert response["Cache-Control"] == "private, no-store"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert response["Content-Security-Policy"] == "default-src 'none'; sandbox"
    with system_access("t"):
        [event] = AuditEvent.objects.filter(action="inbox.attachment_downloaded")
    assert event.metadata == {"email_id": email.pk, "attachment_id": att.pk}
    assert event.actor_id == world["board"].pk
    # An owner never reaches it, and nothing is logged for the refusal.
    client.force_login(world["owner_a"])
    refused = client.get(reverse("inbox_attachment", kwargs={"pk": email.pk, "file_id": att.pk}))
    assert refused.status_code in (403, 404)
    with system_access("t"):
        assert AuditEvent.objects.filter(action="inbox.attachment_downloaded").count() == 1
