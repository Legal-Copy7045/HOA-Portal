"""Persona walks for 0.91.0 (D203): bulk actions for low-risk items only.

The president ticks homes due a reminder on Collections, confirms "Send 2
reminders", and the worker sends each through the single step: the sole
owner is emailed, the president's own home is skipped with the reason. The
manager assigns Inbox conversations to themselves in one go. The auditor,
an ARC reviewer and an owner are refused (nothing changes); a signed-out
visitor is sent to sign in; a decision posted as a bulk action is 404.

Every scenario runs in the shared persona world's savepoint and asserts what
changed, and that a refusal changed nothing. All data is fictional."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

pytestmark = pytest.mark.django_db

CITE = "Collection policy, Board resolution 2027-02 (persona demo)"


def _due_reminders(world, *keys):
    """A recorded collection policy and a 20-day-old charge on each persona's
    home, so the next step of each is the reminder, due today."""
    from community import services as community
    from core.policy import SYSTEM
    from ledger import collection_policy as cp
    from ledger import services as ledger
    from ledger.models import EntryKind

    for key, value in {"reminder": 15, "first_notice": 30, "second_notice": 60}.items():
        community.set_rule(
            key=f"collections.{key}_days", value=str(value), citation=CITE, actor=SYSTEM
        )
    lots = []
    for key in keys:
        lot = world[key].lot
        ledger.post_charge(
            lot=lot,
            kind=EntryKind.OTHER_CHARGE,
            amount_cents=15000,
            description="Assessment share (persona test)",
            posted_on=timezone.localdate() - datetime.timedelta(days=20),
            actor=SYSTEM,
        )
        t = cp.timeline(lot, today=timezone.localdate())
        assert t.next_key == cp.REMINDER and t.due, key
        lots.append(lot)
    return lots


@pytest.mark.scenario("board.bulk_actions", persona="president")
def test_the_president_sends_two_reminders_and_their_own_home_is_skipped(
    world, as_, effects, background_worker
):
    from ledger.models import CourtesyReminder

    theirs, own = _due_reminders(world, "sole_owner", "president")
    client = as_("president")
    html = client.get(reverse("collections")).content.decode()
    assert f'data-testid="remind-pick-{theirs.pk}"' in html
    assert "Select all on this page" in html
    url = reverse("bulk_confirm", args=["collections.reminder"])
    confirm = client.post(url, {"ids": [theirs.pk, own.pk]}).content.decode()
    assert "Send 2 reminders" in confirm
    effects.mark()
    with background_worker():
        response = client.post(url, {"ids": [theirs.pk, own.pk], "step": "go"})
    result = client.get(response["Location"]).content.decode()
    assert "Done: 1 reminder" in result and own.label in result
    with_reminder = set(
        CourtesyReminder.objects.unscoped("persona").values_list("lot_id", flat=True)
    )
    assert theirs.pk in with_reminder and own.pk not in with_reminder
    assert any("past due" in m.subject for m in effects.emailed("sole_owner"))
    assert not effects.emailed("president")
    assert {e.metadata["target_id"] for e in effects.audit("bulk.item")} == {theirs.pk, own.pk}
    (batch,) = effects.audit("bulk.batch")
    assert (batch.metadata["done"], batch.metadata["skipped"]) == (1, 1)


@pytest.mark.scenario("board.bulk_actions", persona="manager")
def test_the_manager_assigns_three_inbox_conversations_to_themselves(world, as_, effects):
    from comms import inbox_speed
    from comms.models import InboundEmail, InboxAuth, InboxHold, InboxState
    from core.models import FeatureSetting
    from core.scoping import system_access

    FeatureSetting.objects.update_or_create(key="inbox", defaults={"enabled": True})
    now = timezone.now()
    with system_access("persona: inbox email"):
        emails = [
            InboundEmail.objects.create(
                dedupe=f"bulk-persona-{n}",
                message_id=f"bulk-persona-{n}@mail.example",
                sender_address=f"vendor{n}@vendors.example",
                sender_hash=f"bulk-persona-{n}",
                to_address="board@oakcreek.example",
                subject=f"Quote for the gate {n}",
                text="Fictional.",
                received_at=now,
                imported_at=now,
                auth=InboxAuth.CHECKED,
                state=InboxState.INBOX,
                hold=InboxHold.OTHER,
            )
            for n in range(3)
        ]
    client = as_("manager")
    effects.mark()
    response = client.post(
        reverse("bulk_confirm", args=["inbox.claim"]),
        {"emails": [e.pk for e in emails], "step": "go"},
    )
    assert response.status_code == 302
    manager = world.user("manager")
    for e in emails:
        assert inbox_speed.current_claim(e).actor_id == manager.pk
    assert len(effects.audit("inbox.claimed")) == 3
    assert len(effects.audit("bulk.item")) == 3


@pytest.mark.scenario("board.bulk_actions", persona="auditor")
@pytest.mark.parametrize("who", ["auditor", "arc_reviewer", "sole_owner"])
def test_nobody_without_the_single_action_sends_reminders_in_bulk(world, as_, effects, who):
    (lot,) = _due_reminders(world, "two_lots")
    effects.mark()
    url = reverse("bulk_confirm", args=["collections.reminder"])
    response = as_(who).post(url, {"ids": [lot.pk], "step": "go"})
    assert response.status_code == 403
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("board.bulk_actions", persona="anonymous")
def test_a_signed_out_visitor_is_sent_to_sign_in(world, client, effects):
    effects.mark()
    response = client.post(reverse("bulk_confirm", args=["collections.reminder"]), {"ids": [1]})
    assert response.status_code == 302 and "login" in response["Location"]
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("board.bulk_actions", persona="president")
@pytest.mark.parametrize("key", ["ledger.writeoff", "collections.first", "arc.decide"])
def test_a_decision_posted_as_a_bulk_action_is_404(world, as_, effects, key):
    effects.mark()
    response = as_("president").post(
        reverse("bulk_confirm", args=[key]), {"ids": [1], "step": "go"}
    )
    assert response.status_code == 404
    assert effects.nothing_changed(), effects.changes()
