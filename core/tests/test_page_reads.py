"""Pages stay quick with every automation on (D-SPEED-SHARED, 2026-12-27).

``test_board_page_speed`` holds the demo community as it is seeded, with no
automation on. With all of them on, the treasurer's front page took 715 database
reads and My items 621, because parts of one page each read the same thing for
themselves: the journal once per card, the approvals of the automations once
per automation, the reviewers' homes, a vendor or a name once per row.

A page that is only read (``core.request_cache``) now reads each of them once.
These tests hold the counts, and hold that nothing a person sees changed: what
is shared on a page must be exactly what is read afresh without it, as a form
that is sent and the worker still do.
"""

from __future__ import annotations

import contextlib
import datetime

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from community.tests.factories import enroll_totp
from core import request_cache
from core.scoping import system_access
from core.tests import clock, seeded_copy

pytestmark = pytest.mark.django_db

# The most reads with every automation on, a little above what each takes (the demo's
# waiting work moves with the day it is seeded). Look for a read per row, or one that two
# parts of the page both make, before raising one. The board's leave room for January, when its
# pages also read the year's payments to vendors for the 1099s (about 10 reads, whoever was paid).
MY_ITEMS = {
    "president": 560,
    "vice_president": 555,
    "treasurer": 545,
    "secretary": 545,
    "director": 545,
    "manager": 350,
    "arc_reviewer": 115,
    "auditor": 28,
    "sysadmin": 30,
    "owner": 80,
    "tenant": 33,
}
FRONT_PAGE = {"president": 605, "treasurer": 595, "manager": 400, "arc_reviewer": 162, "owner": 115}


@pytest.fixture(scope="module")
def _seeded(django_db_setup, django_db_blocker):
    with django_db_blocker.unblock(), seeded_copy.demo_module() as ready:
        from community.tests.test_demo_coverage import _persona_users
        from operations import standing
        from operations.tests.standing_helpers import turn_on

        with system_access("page reads"):
            users = _persona_users()
        for user in users.values():
            enroll_totp(user)
        with clock.at(ready):
            for kind, spec in standing.SPECS.items():
                if not spec.per_vendor:
                    turn_on(
                        kind,
                        by=users["president"],
                        second=users["treasurer"],
                        limits={
                            limit.key: 5 if limit.default is None else limit.default
                            for limit in spec.limits
                        },
                    )
        yield users, ready


@pytest.fixture
def seeded(_seeded):
    users, ready = _seeded
    with clock.at(ready):
        yield users


@contextlib.contextmanager
def a_page():
    """As while a page is only read (``RequestCacheMiddleware``)."""
    token = request_cache._store.set({})
    try:
        yield
    finally:
        request_cache._store.reset(token)


def reads(fn):
    with CaptureQueriesContext(connection) as q:
        result = fn()
    return result, len(q.captured_queries)


def test_every_automation_is_on(seeded):
    from operations import standing

    kinds = {k for k, spec in standing.SPECS.items() if not spec.per_vendor}
    assert len(kinds) > 10
    assert all(standing.in_force(kind) is not None for kind in kinds)


@pytest.mark.parametrize("key", MY_ITEMS)
def test_my_items_with_every_automation_on(seeded, key):
    """Within its reads, and the very items worked out without sharing anything."""
    from core import my_items

    fresh = my_items.items_for(seeded[key])  # also the process's own first reads
    with a_page():
        shared, n = reads(lambda: my_items.items_for(seeded[key]))
    assert shared == fresh
    assert n <= MY_ITEMS[key], f"{key}: My items took {n} reads (at most {MY_ITEMS[key]})"


@pytest.mark.parametrize("key", FRONT_PAGE)
def test_the_front_page_with_every_automation_on(client, seeded, key):
    client.force_login(seeded[key])
    client.get(reverse("home"))  # the first visit's set-up reads
    response, n = reads(lambda: client.get(reverse("home")))
    assert response.status_code == 200
    assert n <= FRONT_PAGE[key], f"{key}: the front page took {n} reads (at most {FRONT_PAGE[key]})"


# --- What is shared is what is read afresh ---------------------------------------------------


@pytest.mark.parametrize("basis", ["accrual", "modified_cash"])
def test_a_page_reads_the_journal_once_with_the_same_lines(seeded, basis):
    """Any span, also one before the books or past this year, and in any order."""
    from ledger.books import funds, journal

    first, today = funds.books_start(), timezone.localdate()
    day = datetime.timedelta(days=1)
    spans = [
        (today.replace(day=1), today),
        (datetime.date(today.year, 1, 1), datetime.date(today.year, 12, 31)),
        (first, today),
        (first - 60 * day, first + 40 * day),
        (today - 400 * day, today - 35 * day),
        (today, today + 500 * day),
        (today + day, today),
    ]

    def plain(lines):
        # ``pair`` only ties the two sides of an entry together: its number may differ.
        fields = [f for f in journal.JLine.__dataclass_fields__ if f != "pair"]
        return [tuple(repr(getattr(line, f)) for f in fields) for line in lines]

    def pairs(lines):
        met: dict = {}
        return [met.setdefault(line.pair, len(met)) for line in lines]

    fresh = [journal.journal(start, end, basis) for start, end in spans]
    with a_page():
        shared = [journal.journal(start, end, basis) for start, end in spans]
        _again, n = reads(lambda: journal.journal(*spans[0], basis))
    assert n == 0
    assert sum(len(lines) for lines in fresh) > 100
    for span, one, other in zip(spans, shared, fresh, strict=True):
        assert plain(one) == plain(other), span
        assert pairs(one) == pairs(other), span


def test_the_homes_recused_from_every_open_request_are_the_same(seeded):
    from arc import services as arc
    from arc.models import OPEN_STATES, ArcRequest

    with system_access("test"):
        requests = list(ArcRequest.objects.filter(state__in=OPEN_STATES))
    assert len(requests) > 2
    fresh = [arc.recusal_lots(r) for r in requests]
    assert any(len(lots) > 1 for lots in fresh)
    with a_page():
        arc.expect_many_recusal_checks()
        shared, n = reads(lambda: [arc.recusal_lots(r) for r in requests])
    assert shared == fresh and n == 3


def test_the_files_and_warnings_of_every_invoice_are_the_same(seeded):
    from operations import spending
    from operations.models import Invoice

    invoices = list(Invoice.objects.select_related("vendor", "entered_by", "category"))
    memo = spending.read_together(invoices)
    fresh = [spending.approval_view(i) for i in invoices]
    assert [spending.approval_view(i, memo) for i in invoices] == fresh
    assert {view["has_file"] for view in fresh} == {True, False}


def test_a_later_scan_of_an_invoice_file_counts(seeded):
    """The newest scan decides, also when the files of many invoices are read together."""
    from documents.models import Attachment, AttachmentScan, ScanResult
    from operations import spending
    from operations.models import Invoice

    clean = next(i for i in Invoice.objects.all() if spending.has_clean_file(i))
    for attachment in Attachment.objects.filter(
        owner_type="operations.invoice", owner_id=str(clean.pk)
    ):
        AttachmentScan.objects.create(
            attachment=attachment, result=ScanResult.INFECTED, scanner="test"
        )
    memo = spending.read_together([clean])
    assert spending.approval_view(clean, memo)["has_file"] is False
    assert spending.has_clean_file(clean) is False


def test_the_homes_that_may_still_vote_are_the_same(seeded):
    from governance.models import Vote
    from governance.services import ballot_choices_for

    votes = list(Vote.objects.filter(status="open"))
    assert len(votes) > 1
    users = [u for key, u in seeded.items() if key.startswith(("owner", "president"))]

    def choices(user):
        out = []
        for vote in votes:
            found = ballot_choices_for(vote, user)
            out.append((found["can_vote"], [(lot.pk, lot.by_proxy) for lot in found["lots"]]))
        return out

    fresh = [choices(u) for u in users]
    with a_page():
        shared = [choices(u) for u in users]
    assert shared == fresh
    assert any(can for person in fresh for can, _lots in person)


def test_names_and_vendors_are_the_same(seeded):
    from core.people import display_name
    from operations import vendor_onboarding
    from operations.models import Vendor

    vendors = list(Vendor.objects.all())
    people = [*seeded.values(), None]
    names = [display_name(u) for u in people]
    papers = [vendor_onboarding.coi_expires_on(v) for v in vendors]
    profiles = [getattr(vendor_onboarding.profile_of(v), "pk", None) for v in vendors]
    with a_page():
        assert [display_name(u) for u in people] == names
        assert [vendor_onboarding.coi_expires_on(v) for v in vendors] == papers
        assert [getattr(vendor_onboarding.profile_of(v), "pk", None) for v in vendors] == profiles


# --- Never older than a change ---------------------------------------------------------------


def test_an_automation_turned_off_is_off_at_once(seeded):
    """A write drops what the page read, and away from a page nothing is kept."""
    from operations import standing
    from operations.standing_models import StandingApprovalStep, StandingStepKind

    kind = next(k for k, spec in standing.SPECS.items() if not spec.per_vendor)
    with a_page():
        state = standing.in_force(kind)
        assert state is not None
        assert reads(lambda: standing.in_force(kind))[1] == 0
        StandingApprovalStep.objects.create(
            approval=state.approval, step=StandingStepKind.ENDED, by=seeded["president"]
        )
        assert standing.in_force(kind) is None
    assert standing.in_force(kind) is None
    assert reads(lambda: standing.in_force(kind))[1] > 0


def test_away_from_a_page_nothing_is_kept(seeded):
    """The worker and a form that is sent read what decides afresh, every time."""
    from ledger import accounting, disbursements
    from ledger.models import AccountingSetup
    from ledger.services import balances

    for read in (
        balances,
        disbursements.board_person_ids,
        AccountingSetup.get,
        lambda: accounting._cleared_ids("deposit"),
    ):
        first, second = reads(read), reads(read)
        assert first[1] and first == second


def test_a_changed_answer_is_the_callers_own(seeded):
    """What is handed out can be changed without changing it for the rest of the page."""
    from ledger import disbursements
    from ledger.services import balances

    with a_page():
        for read in (balances, disbursements.board_person_ids):
            before = read()
            assert before
            read().clear()
            assert read() == before


def test_an_address_belongs_to_its_feature_whatever_is_on(seeded):
    """Which feature an address belongs to is kept; whether it is on is not."""
    from core import features

    key, path = features.BY_URL["announcements"], reverse("announcements")
    assert features.path_enabled(path, states_={key: True}) is True
    assert features.path_enabled(path + "?a=1", states_={key: False}) is False
    assert features.path_enabled("/no/such/page/", states_={}) is True
