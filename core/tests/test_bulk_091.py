"""Bulk actions for low-risk board items only (D203, 0.91.0, owner 2026-12-10).

The allowlist guard (no Approval rules row, decision or money action is ever
bulk), direct POSTs to anything else refused, each item through the single
action's own service (permission, scoping, own matters), refused items
skipped with their reason, one audit row per item plus one per batch (ids
only), the email batch on the worker's email queue one at a time, and the
confirm step's queries fixed whatever the number of items. Fictional data."""

from __future__ import annotations

import datetime
import itertools

import pytest
from django.core import mail
from django.http import QueryDict
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import inbox_speed, inbox_ui
from comms.models import InboundEmail, InboundEmailPerson, InboxAuth, InboxHold, InboxState
from community import services as community
from community.models import Person, Role
from community.tests.factories import LotFactory, make_member
from core import approval_rules, batch_decisions, bulk
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import services as ledger
from ledger.models import CourtesyReminder, EntryKind

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]

# The reviewed allowlist (D203). Adding a bulk action changes this line and
# passes the guard below; a decision, approval, vote or money action cannot.
ALLOWED = {"collections.reminder", "inbox.claim", "resolutions.read"}
_n = itertools.count(1)


# --- The allowlist guard -------------------------------------------------------------------


def test_the_allowlist_is_exactly_the_reviewed_actions():
    assert set(bulk.actions()) == ALLOWED


@pytest.mark.parametrize("key", sorted(ALLOWED))
def test_no_registered_action_is_a_decision_an_approval_rule_or_money(key):
    action = bulk.get(key)
    assert bulk.forbidden(action) == [], key
    assert key not in approval_rules.REGISTRY
    batch_decisions._load()
    assert key not in batch_decisions.KINDS


@pytest.mark.parametrize(
    ("key", "permission", "service"),
    [
        ("ledger.writeoff", "ledger.writeoff", "ledger.services.post_charge"),
        ("arc.vote", "arc.intake", "arc.services.remind_voter"),
        ("payments.refund", "collections.manage", "ledger.collection_policy.take_step"),
        ("x.thing", "collections.manage", "core.approval_rules.record_alone"),
    ],
)
def test_the_guard_refuses_a_decision_or_money_action(key, permission, service):
    fake = bulk.Action(
        key=key,
        permission=permission,
        service=service,
        verb="Do",
        noun=("one", "many"),
        what="x",
        page="collections",
        targets=lambda actor: None,
        handler=lambda t, a, r: None,
    )
    assert bulk.forbidden(fake)


def test_every_approval_rules_row_is_refused_as_bulk():
    for key in approval_rules.REGISTRY:
        fake = bulk.Action(
            key=key,
            permission="collections.manage",
            service="ledger.collection_policy.take_step",
            verb="Do",
            noun=("one", "many"),
            what="x",
            page="collections",
            targets=lambda actor: None,
            handler=lambda t, a, r: None,
        )
        assert "it is an Approval rules row" in bulk.forbidden(fake), key


@pytest.mark.parametrize(
    "key", ["ledger.writeoff", "collections.first", "approval_rules.loosen", "seat_nomination"]
)
def test_anything_not_on_the_allowlist_is_404_by_direct_post(client, key):
    board = make_member(board=True)
    client.force_login(board)
    response = client.post(reverse("bulk_confirm", args=[key]), {"ids": ["1"], "step": "go"})
    assert response.status_code == 404
    assert not AuditEvent.objects.filter(action__startswith="bulk.").exists()


# --- Collections reminders (email, on the worker) ------------------------------------------


CITE = "Collection policy, Board resolution 2027-02 (demo)"


def _policy(board):
    for key, value in {"reminder": 15, "first_notice": 30, "second_notice": 60}.items():
        community.set_rule(
            key=f"collections.{key}_days", value=str(value), citation=CITE, actor=board
        )


def _owe(lot, days=20):
    ledger.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=15000,
        description="Assessment share (test)",
        posted_on=timezone.localdate() - datetime.timedelta(days=days),
        actor=SYSTEM,
    )


@pytest.fixture
def homes():
    board = make_member(board=True)
    make_member(board=True)  # a second board member: own matters have someone else
    lots = [LotFactory(street_address=f"{n} Maple Court") for n in range(1, 5)]
    for n, lot in enumerate(lots):
        make_member(lots=[lot], email=f"owner{n}@owners.example")
        _owe(lot)
    own = LotFactory(street_address="9 Board Lane")
    board_owner = make_member(board=True, lots=[own], email="bo@owners.example")
    _owe(own)
    _policy(board)
    return {"board": board, "lots": lots, "own": own, "board_owner": board_owner}


def _go(client, user, key, ids, **extra):
    client.force_login(user)
    return client.post(
        reverse("bulk_confirm", args=[key]), {"ids": [str(i) for i in ids], "step": "go", **extra}
    )


def test_the_collections_page_offers_ticks_on_due_reminders_and_a_bar(client, homes):
    client.force_login(homes["board"])
    html = client.get(reverse("collections")).content.decode()
    assert 'data-testid="bulk-bar-remind-pick"' in html
    for lot in homes["lots"]:
        assert f'data-testid="remind-pick-{lot.pk}"' in html
    assert "Select all on this page" in html


def test_the_confirm_step_names_exactly_what_will_happen(client, homes):
    client.force_login(homes["board"])
    ids = [lot.pk for lot in homes["lots"]]
    response = client.post(reverse("bulk_confirm", args=["collections.reminder"]), {"ids": ids})
    html = response.content.decode()
    assert response.status_code == 200
    assert "Send 4 reminders" in html
    assert not mail.outbox and not CourtesyReminder.objects.unscoped("t").exists()


def test_select_all_on_this_page_takes_the_pages_ids(client, homes):
    client.force_login(homes["board"])
    ids = [str(lot.pk) for lot in homes["lots"][:3]]
    response = client.post(
        reverse("bulk_confirm", args=["collections.reminder"]),
        {"all_on_page": "1", "page_ids": ids},
    )
    assert "Send 3 reminders" in response.content.decode()


def test_reminders_go_one_by_one_on_the_worker_and_own_home_is_skipped(
    client, homes, background_worker
):
    ids = [lot.pk for lot in homes["lots"]] + [homes["own"].pk, 999999]
    with background_worker():
        response = _go(client, homes["board_owner"], "collections.reminder", ids)
    assert response.status_code == 302
    run_url = response["Location"]
    assert CourtesyReminder.objects.unscoped("t").count() == 4
    assert len(mail.outbox) == 4
    html = client.get(run_url).content.decode()
    assert "Done: 4 reminders" in html
    assert "9 Board Lane" in html  # own home: skipped with the reason
    assert "One you cannot see here" in html  # an id out of scope is never named
    # Each item audited by id; one batch row.
    items = AuditEvent.objects.filter(action="bulk.item")
    assert items.count() == 6
    assert {e.metadata["target_id"] for e in items} == set(ids)
    assert items.filter(metadata__done=True).count() == 4
    batch = AuditEvent.objects.get(action="bulk.batch")
    assert batch.metadata["done"] == 4 and batch.metadata["skipped"] == 2
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()
    # The single action's own audit row, item by item.
    assert AuditEvent.objects.filter(action="collections.reminder_sent").count() == 4


def test_a_second_press_sends_nothing_twice(client, homes, background_worker):
    ids = [lot.pk for lot in homes["lots"]]
    with background_worker():
        _go(client, homes["board"], "collections.reminder", ids, run_key="press-1")
        _go(client, homes["board"], "collections.reminder", ids, run_key="press-2")
    assert CourtesyReminder.objects.unscoped("t").count() == 4
    assert len(mail.outbox) == 4


def test_the_email_batch_goes_on_the_email_queue_one_batch_at_a_time(client, homes, monkeypatch):
    from core import tasks

    seen = {}

    class Job:
        def defer(self, **kw):
            return 1

    def configure(**options):
        seen.update(options)
        return Job()

    monkeypatch.setattr(tasks.background_run, "configure", configure)
    response = _go(client, homes["board"], "collections.reminder", [homes["lots"][0].pk])
    assert response.status_code == 302
    # on_commit does not fire inside the test transaction; defer by hand.
    from core import background
    from core.models import BackgroundRun

    run = BackgroundRun.objects.get(kind=bulk.BACKGROUND_KIND)
    background._defer(run.pk)
    assert seen["queue"] == "email" and seen["lock"] == bulk.EMAIL_LOCK
    # While it waits, another batch of emails is refused as a whole.
    response = _go(client, homes["board"], "collections.reminder", [homes["lots"][1].pk])
    assert response.status_code == 302 and response["Location"] == reverse("collections")
    assert BackgroundRun.objects.filter(kind=bulk.BACKGROUND_KIND).count() == 1


def test_the_result_page_is_the_requesters_only(client, homes, background_worker):
    with background_worker():
        response = _go(client, homes["board"], "collections.reminder", [homes["lots"][0].pk])
    other = make_member(board=True)
    client.force_login(other)
    assert client.get(response["Location"]).status_code == 404


def test_another_board_member_cannot_requeue_someone_elses_failed_batch(client, homes):
    """E-4 (0.91.0 review): the run key carries the requester; the same form
    token posted by someone else never re-queues or takes over the batch."""
    from core.models import BackgroundRun

    ids = [homes["lots"][0].pk]
    _go(client, homes["board"], "collections.reminder", ids, run_key="shared-token")
    run = BackgroundRun.objects.get(kind=bulk.BACKGROUND_KIND)
    assert run.key == f"{bulk.BACKGROUND_KIND}:{homes['board'].pk}:shared-token"
    BackgroundRun.objects.filter(pk=run.pk).update(state=BackgroundRun.State.FAILED)
    other = make_member(board=True)
    _go(client, other, "collections.reminder", ids, run_key="shared-token")
    run.refresh_from_db()
    assert run.state == BackgroundRun.State.FAILED and run.requested_by_id == homes["board"].pk
    # A run under another's key that someone else asked for is refused outright.
    BackgroundRun.objects.exclude(pk=run.pk).delete()
    BackgroundRun.objects.filter(pk=run.pk).update(key=f"{bulk.BACKGROUND_KIND}:{other.pk}:t2")
    with pytest.raises(bulk.BulkError, match="someone else"):
        bulk.start_email_run(  # nosec B106 - a form token for the test, not a password
            bulk.get("collections.reminder"), other, ids, token="t2", page="/"
        )


@pytest.mark.parametrize("who", ["owner", "auditor", "arc"])
def test_people_without_the_single_actions_permission_get_403(client, homes, who):
    user = {
        "owner": lambda: make_member(lots=[homes["lots"][0]]),
        "auditor": lambda: make_member(roles=[Role.AUDITOR]),
        "arc": lambda: make_member(roles=[Role.ARC_REVIEWER]),
    }[who]()
    response = _go(client, user, "collections.reminder", [homes["lots"][1].pk])
    assert response.status_code == 403
    assert not CourtesyReminder.objects.unscoped("t").exists()


def test_more_than_a_page_is_refused_as_a_whole(client, homes):
    ids = list(range(1, bulk.MAX_ITEMS + 2))
    response = _go(client, homes["board"], "collections.reminder", ids)
    assert response.status_code == 302
    assert not AuditEvent.objects.filter(action__startswith="bulk.").exists()


def test_the_confirm_steps_queries_do_not_grow_with_the_items(client, homes):
    from django.db import connection

    client.force_login(homes["board"])
    url = reverse("bulk_confirm", args=["collections.reminder"])
    counts = []
    for ids in ([homes["lots"][0].pk], [lot.pk for lot in homes["lots"]]):
        client.post(url, {"ids": ids})  # warm the per-request caches the same way
        with CaptureQueriesContext(connection) as ctx:
            client.post(url, {"ids": ids})
        counts.append(len(ctx))
    assert counts[0] == counts[1], counts


# --- Inbox: assign the selected to me ------------------------------------------------------


@pytest.fixture
def inbox(monkeypatch):
    from core.models import FeatureSetting

    FeatureSetting.objects.update_or_create(key="inbox", defaults={"enabled": True})
    monkeypatch.setattr(inbox_ui, "_reply_address", lambda: "board@oakcreek.example")
    lot_a = LotFactory(street_address="1 Alpha Way")
    owner_a = make_member(lots=[lot_a], email="pat@owners.example")
    with system_access("t"):
        person_a = Person.objects.get(user=owner_a)
    return {
        "board": make_member(board=True),
        "board2": make_member(board=True),
        "board_at_a": make_member(board=True, lots=[lot_a], email="lee@owners.example"),
        "manager": make_member(roles=[Role.MANAGER]),
        "person_a": person_a,
    }


def _email(people=(), subject="Hi"):
    n = next(_n)
    now = timezone.now()
    with system_access("test"):
        email = InboundEmail.objects.create(
            dedupe=f"b{n}",
            message_id=f"b{n}@mail.example",
            sender_address=f"sender{n}@else.example",
            sender_hash=f"bh{n}",
            to_address="board@oakcreek.example",
            subject=subject,
            text="Hello there",
            received_at=now,
            imported_at=now,
            auth=InboxAuth.CHECKED,
            state=InboxState.INBOX,
            hold=InboxHold.NO_MATCH if people else InboxHold.OTHER,
        )
        for p in people:
            InboundEmailPerson.objects.create(email=email, person=p)
    return email


def test_the_inbox_bar_offers_assign_the_selected_to_me(client, inbox):
    _email()
    client.force_login(inbox["manager"])
    html = client.get(reverse("inbox") + "?view=all").content.decode()
    assert "Assign the selected to me" in html


def test_assign_skips_own_household_and_someone_elses_and_audits_each(client, inbox):
    plain = [_email(subject=f"Gate {n}") for n in range(3)]
    own = _email(people=[inbox["person_a"]], subject="From my own household")
    held = _email(subject="Held by another")
    inbox_speed.claim(held, inbox["board2"])
    ids = [e.pk for e in [*plain, own, held]]
    response = _go(client, inbox["board_at_a"], "inbox.claim", ids)
    assert response.status_code == 302
    for e in plain:
        assert inbox_speed.current_claim(e).actor_id == inbox["board_at_a"].pk
    assert inbox_speed.current_claim(own) is None
    assert inbox_speed.current_claim(held).actor_id == inbox["board2"].pk
    shown = [str(m) for m in response.wsgi_request._messages]
    assert any("Done: 3 conversations to me" in m for m in shown)
    assert any(m.startswith("Skipped: From my own household.") for m in shown)
    assert any(m.startswith("Skipped: Held by another.") for m in shown)
    assert AuditEvent.objects.filter(action="bulk.item").count() == 5
    # The single claim's own audit row per email (the setup's claim by board2 is the 4th).
    claimed = AuditEvent.objects.filter(action="inbox.claimed", actor=inbox["board_at_a"])
    assert claimed.count() == 3
    assert not mail.outbox  # nothing emailed; claiming tells no one


def test_a_two_email_conversations_checkbox_assigns_both(client, inbox):
    """B-1 (0.91.0 review): a conversation's checkbox carries "12,15"."""
    first, second = _email(subject="Pool gate"), _email(subject="Re: Pool gate")
    client.force_login(inbox["board"])
    response = client.post(
        reverse("bulk_confirm", args=["inbox.claim"]),
        {"ids": [f"{first.pk},{second.pk}"], "step": "go"},
    )
    assert response.status_code == 302
    for e in (first, second):
        assert inbox_speed.current_claim(e).actor_id == inbox["board"].pk
    assert bulk.chosen_ids(bulk.get("inbox.claim"), QueryDict("ids=3,x,4&ids=-1,3")) == [3, 4]


def test_owners_and_arc_reviewers_cannot_assign_in_bulk(client, inbox):
    e = _email()
    arc = make_member(roles=[Role.ARC_REVIEWER])
    assert _go(client, arc, "inbox.claim", [e.pk]).status_code == 403
    owner = make_member(lots=[LotFactory()])
    assert _go(client, owner, "inbox.claim", [e.pk]).status_code == 403
    assert inbox_speed.current_claim(e) is None


# --- Resolutions: mark the selected read ---------------------------------------------------


def test_mark_the_selected_resolutions_read_for_this_login_only(client):
    from governance.models import Resolution, ResolutionRead

    board = make_member(board=True)
    owner = make_member(lots=[LotFactory()])
    with system_access("t"):
        rows = [
            Resolution.objects.create(
                number=f"2026-B{n}",
                title=f"Pool hours {n}",
                text="Fictional.",
                adopted_on=timezone.localdate(),
                votes_for=3,
                recorded_by=board,
            )
            for n in range(3)
        ]
    client.force_login(owner)
    html = client.get(reverse("resolutions")).content.decode()
    assert 'data-testid="bulk-bar-read-pick"' in html
    response = _go(client, owner, "resolutions.read", [rows[0].pk, rows[1].pk])
    assert response.status_code == 302
    with system_access("t"):
        assert set(
            ResolutionRead.objects.filter(user=owner).values_list("resolution", flat=True)
        ) == {
            rows[0].pk,
            rows[1].pk,
        }
        assert not ResolutionRead.objects.filter(user=board).exists()
    assert AuditEvent.objects.get(action="bulk.batch").metadata["done"] == 2
