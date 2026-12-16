"""Inbox speed (0.74.0, owner 2026-12-04): the eight suggestions the owner
chose. One-click suggested item, board filing rules (suggest, never file),
saved replies (filled in, edited before Send, never sent by themselves),
"Jane is handling this" (take over with a note), conversations in one row,
snooze and follow-up reminders (My items of the person who set them), age
colors with text, and the daily Inbox email to board members (counts and
numbers only; each can turn it off; testers-only on a test system).
Authorization, scoping (404 outside), own-household refusals, append-only
actions and audit by ids. Fictional data only."""

from __future__ import annotations

import datetime
import itertools
import re

import pytest
from django.core import mail as outbox
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import inbox_speed, inbox_ui
from comms.models import (
    InboundEmail,
    InboundEmailPerson,
    InboxAction,
    InboxActionKind,
    InboxAuth,
    InboxDigestChoice,
    InboxFilingRule,
    InboxHold,
    InboxSavedReply,
    InboxState,
    InboxTag,
    InboxTopicAddress,
    InboxTopicKind,
)
from community.models import Person, Role
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db
DOMAIN = "oakcreek.example"
_n = itertools.count(1)


@pytest.fixture(autouse=True)
def inbox_on(monkeypatch):
    from core.models import FeatureSetting

    FeatureSetting.objects.update_or_create(key="inbox", defaults={"enabled": True})
    monkeypatch.setattr(inbox_ui, "_reply_address", lambda: f"board@{DOMAIN}")


@pytest.fixture
def w():
    from operations import services as ops

    lot_a = LotFactory(street_address="1 Alpha Way")
    lot_b = LotFactory(street_address="2 Bravo Way")
    owner_a = make_member(lots=[lot_a], email="pat@owners.example")
    owner_b = make_member(lots=[lot_b], email="sam@owners.example")
    board = make_member(board=True, email="jane.board@example.com")
    board2 = make_member(board=True, email="ken.board@example.com")
    board_at_a = make_member(board=True, lots=[lot_a], email="lee@owners.example")
    manager = make_member(roles=[Role.MANAGER], email="mo.manager@example.com")
    auditor = make_member(roles=[Role.AUDITOR])
    arc = make_member(roles=[Role.ARC_REVIEWER])
    req_a = ops.submit_request(
        lot=lot_a,
        request_type="maintenance",
        subject="Gate squeaks",
        description="x",
        actor=owner_a,
    )
    req_b = ops.submit_request(
        lot=lot_b,
        request_type="maintenance",
        subject="Bravo mailbox",
        description="x",
        actor=owner_b,
    )
    return {
        "lot_a": lot_a,
        "lot_b": lot_b,
        "owner_a": owner_a,
        "owner_b": owner_b,
        "person_a": _person(owner_a),
        "person_b": _person(owner_b),
        "board": board,
        "board2": board2,
        "board_at_a": board_at_a,
        "manager": manager,
        "auditor": auditor,
        "arc": arc,
        "req_a": req_a,
        "req_b": req_b,
    }


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


def mail(
    *,
    sender="stranger@else.example",
    people=(),
    subject="Hi",
    auth=InboxAuth.CHECKED,
    message_id=None,
    refs="",
    sender_hash=None,
    imported_days_ago=0,
    topic=None,
    hold=None,
):
    n = next(_n)
    at = timezone.now() - datetime.timedelta(days=imported_days_ago)
    with system_access("test"):
        email = InboundEmail.objects.create(
            dedupe=f"s{n}",
            message_id=message_id or f"s{n}@mail.example",
            in_reply_to=refs,
            sender_address=sender,
            sender_hash=sender_hash or f"sh{n}",
            to_address=f"board@{DOMAIN}",
            subject=subject,
            text="Hello there",
            received_at=at,
            imported_at=at,
            auth=auth,
            state=InboxState.INBOX,
            hold=hold or (InboxHold.OTHER if not people and not topic else InboxHold.NO_MATCH),
            topic=topic,
            topic_kind=topic.kind if topic else "",
        )
        for p in people:
            InboundEmailPerson.objects.create(email=email, person=p)
    return email


def actions(email, kind):
    with system_access("t"):
        return list(InboxAction.objects.filter(email=email, kind=kind))


def events(name):
    return AuditEvent.objects.filter(action=name)


def page(client, user, url):
    client.force_login(user)
    response = client.get(url)
    assert response.status_code == 200, url
    return response.content.decode()


# --- 1. The one-click suggested item ----------------------------------------------------------


def test_one_person_with_one_open_item_is_one_button(client, w):
    email = mail(sender="pat@owners.example", people=[w["person_a"]], subject="About my gate")
    html = page(client, w["board"], reverse("inbox_email", args=[email.pk]))
    assert 'data-testid="add-suggested"' in html
    assert "has one open item" in html
    assert f'value="request:{w["req_a"].pk}"' in html
    # The button posts to the usual "Add to an item": every rule still applies.
    client.post(reverse("inbox_add", args=[email.pk]), {"item": f"request:{w['req_a'].pk}"})
    from comms.inbox import current_state

    assert current_state(email) == InboxState.ON_THREAD
    # Viewing the page added nothing by itself.
    other = mail(sender="pat@owners.example", people=[w["person_a"]])
    page(client, w["board"], reverse("inbox_email", args=[other.pk]))
    assert current_state(other) == InboxState.INBOX


def test_the_subject_naming_one_item_is_suggested(client, w):
    from operations import services as ops

    ops.submit_request(
        lot=w["lot_a"],
        request_type="maintenance",
        subject="Fence repair",
        description="x",
        actor=w["owner_a"],
    )
    vague = mail(sender="pat@owners.example", people=[w["person_a"]], subject="Hello")
    assert inbox_speed.suggestion(vague, w["board"], [w["person_a"]]) is None
    named = mail(sender="pat@owners.example", people=[w["person_a"]], subject="Re: Gate squeaks")
    s = inbox_speed.suggestion(named, w["board"], [w["person_a"]])
    assert s is not None and s.choice.pk == w["req_a"].pk and "subject" in s.why
    by_number = mail(
        sender="pat@owners.example", people=[w["person_a"]], subject=f"Request #{w['req_a'].pk}"
    )
    assert inbox_speed.suggestion(by_number, w["board"], [w["person_a"]]).choice.pk == w["req_a"].pk


def test_no_suggestion_for_ones_own_household_or_without_inbox_act(w):
    email = mail(sender="pat@owners.example", people=[w["person_a"]])
    assert inbox_speed.suggestion(email, w["board_at_a"], [w["person_a"]]) is None
    assert inbox_speed.suggestion(email, w["auditor"], [w["person_a"]]) is None


def test_not_checked_mail_needs_the_tick_on_the_suggestion(client, w):
    email = mail(sender="pat@owners.example", people=[w["person_a"]], auth=InboxAuth.NOT_CHECKED)
    html = page(client, w["board"], reverse("inbox_email", args=[email.pk]))
    block = html.split('data-testid="inbox-suggestion"', 1)[1].split("</form>", 1)[0]
    assert 'name="confirmed"' in block and "required" in block


# --- 2. Filing rules --------------------------------------------------------------------------


def _rule(client, user, **data):
    client.force_login(user)
    return client.post(reverse("inbox_rule_create"), data)


def test_board_makes_a_rule_that_only_suggests(client, w):
    tag = InboxTag.objects.get(name_key="maintenance")
    _rule(
        client,
        w["board"],
        name="Pool vendor",
        match="domain",
        value="@Pool.Example",
        tag=tag.pk,
        precheck="1",
    )
    rule = InboxFilingRule.objects.get()
    assert rule.value == "pool.example" and rule.precheck and rule.created_by == w["board"]
    assert events("inbox.rule_created").filter(metadata__rule_id=rule.pk).exists()
    email = mail(sender="billing@mail.pool.example", subject="Invoice")
    html = page(client, w["board"], reverse("inbox_email", args=[email.pk]))
    assert "Pool vendor" in html and "A rule only suggests" in html
    picker = html.split('data-testid="inbox-file"', 1)[1]
    assert f'name="tags" value="{tag.pk}" checked' in picker
    from comms.inbox import current_state

    assert current_state(email) == InboxState.INBOX  # never filed by the rule
    with system_access("t"):
        assert not InboxAction.objects.filter(email=email).exists()


def test_rule_matching():
    def r(match, value):
        return InboxFilingRule(match=match, value=value)

    e = InboundEmail(sender_address="Bills@Pool.Example", subject="Re: Snow removal invoice")
    assert inbox_speed.rule_matches(r("sender", "bills@pool.example"), e)
    assert not inbox_speed.rule_matches(r("sender", "other@pool.example"), e)
    assert inbox_speed.rule_matches(r("domain", "pool.example"), e)
    assert inbox_speed.rule_matches(r("domain", "example"), e)
    assert not inbox_speed.rule_matches(r("domain", "ool.example"), e)
    assert inbox_speed.rule_matches(r("subject", "snow invoice"), e)
    assert not inbox_speed.rule_matches(r("subject", "snow plow"), e)


def test_rule_input_limits(client, w):
    tag = InboxTag.objects.get(name_key="maintenance")
    bad = [
        {"name": "", "match": "domain", "value": "x.example", "tag": tag.pk},
        {"name": "x" * 81, "match": "domain", "value": "x.example", "tag": tag.pk},
        {"name": "A", "match": "sender", "value": "no-at-sign", "tag": tag.pk},
        {"name": "A", "match": "domain", "value": "nodot", "tag": tag.pk},
        {"name": "A", "match": "subject", "value": " ".join(["w"] * 9), "tag": tag.pk},
        {"name": "A", "match": "subject", "value": "<script>", "tag": tag.pk},
        {"name": "A", "match": "bogus", "value": "x", "tag": tag.pk},
        {"name": "A", "match": "subject", "value": "pool"},  # neither tag nor item
        {"name": "A", "match": "subject", "value": "pool", "item": "request:999999"},
        {"name": "A", "match": "subject", "value": "pool", "item": "nonsense"},
    ]
    for data in bad:
        _rule(client, w["board"], **data)
    assert not InboxFilingRule.objects.exists()


def test_only_the_board_keeps_rules_and_they_are_never_deleted(client, w):
    tag = InboxTag.objects.get(name_key="maintenance")
    for who in ("manager", "auditor", "arc", "owner_a"):
        response = _rule(client, w[who], name="X", match="domain", value="x.example", tag=tag.pk)
        assert response.status_code in (403, 404), who
    assert not InboxFilingRule.objects.exists()
    _rule(client, w["board"], name="X", match="domain", value="x.example", tag=tag.pk)
    rule = InboxFilingRule.objects.get()
    client.force_login(w["manager"])
    assert (
        client.post(reverse("inbox_rule_toggle", args=[rule.pk]), {"active": "0"}).status_code
        == 403
    )
    client.force_login(w["board"])
    client.post(reverse("inbox_rule_toggle", args=[rule.pk]), {"active": "0"})
    rule.refresh_from_db()
    assert not rule.active and rule.archived_by == w["board"]
    assert events("inbox.rule_off").exists()
    with pytest.raises(PermissionError):
        rule.delete()
    # A switched-off rule suggests nothing.
    assert inbox_speed.rules_for(mail(sender="a@x.example")) == []


def test_a_rules_item_is_suggested_only_within_the_viewers_scope(client, w):
    _rule(
        client,
        w["board"],
        name="Bravo",
        match="subject",
        value="mailbox",
        item=f"request:{w['req_b'].pk}",
    )
    rule = InboxFilingRule.objects.get()
    email = mail(subject="The mailbox again")
    s = inbox_speed.suggestion(email, w["board"], [], [rule])
    assert s is not None and s.choice.pk == w["req_b"].pk and "Bravo" in s.why
    assert inbox_speed.suggestion(email, w["arc"], [], [rule]) is None  # out of scope


# --- 3. Saved replies -------------------------------------------------------------------------


def test_board_keeps_saved_replies_filled_in_for_the_thread(client, w):
    client.force_login(w["board"])
    client.post(
        reverse("inbox_reply_save"),
        {"title": "Gate fix", "body": "Hello {name}, the gate at {home} is fixed. {board}"},
    )
    reply = InboxSavedReply.objects.get()
    assert events("inbox.saved_reply_created").filter(metadata__reply_id=reply.pk).exists()
    url = reverse("request_detail", args=[w["req_a"].pk])
    html = page(client, w["board"], url + f"?saved_reply={reply.pk}&for=request-{w['req_a'].pk}")
    assert 'data-testid="saved-replies"' in html
    name = w["person_a"].display_name
    assert f"Hello {name}, the gate at 1 Alpha Way is fixed." in html
    # Nothing was sent: the text only sits in the message box.
    from comms.models import ThreadMessage

    with system_access("t"):
        assert not ThreadMessage.objects.filter(body__contains="is fixed").exists()
    # Change it, archive it (never deleted).
    client.post(
        reverse("inbox_reply_save"), {"reply": reply.pk, "title": "Gate fixed", "body": "Hi {name}"}
    )
    reply.refresh_from_db()
    assert reply.title == "Gate fixed" and reply.changed_by == w["board"]
    client.post(reverse("inbox_reply_toggle", args=[reply.pk]), {"active": "0"})
    reply.refresh_from_db()
    assert not reply.active
    assert 'data-testid="saved-replies"' not in page(client, w["board"], url)
    with pytest.raises(PermissionError):
        reply.delete()


def test_owners_and_the_manager_cannot_keep_saved_replies_and_owners_never_see_them(client, w):
    for who in ("manager", "owner_a", "auditor"):
        client.force_login(w[who])
        response = client.post(reverse("inbox_reply_save"), {"title": "T", "body": "B"})
        assert response.status_code in (403, 404), who
    assert not InboxSavedReply.objects.exists()
    InboxSavedReply.objects.create(title="T", title_key="t", body="Secret words for {name}")
    url = reverse("request_detail", args=[w["req_a"].pk])
    html = page(client, w["owner_a"], url + "?saved_reply=1")
    assert "saved-replies" not in html and "Secret words" not in html
    # The manager uses them on a thread they write on.
    assert 'data-testid="saved-replies"' in page(client, w["manager"], url)


def test_saved_reply_limits_and_plain_filling(w):
    with pytest.raises(inbox_speed.SpeedError):
        inbox_speed.save_reply(w["board"], title="", body="x")
    with pytest.raises(inbox_speed.SpeedError):
        inbox_speed.save_reply(w["board"], title="T", body="x" * 4001)
    with pytest.raises(inbox_speed.SpeedError):
        inbox_speed.save_reply(w["board"], title="<b>", body="x")
    inbox_speed.save_reply(w["board"], title="Same", body="x")
    with pytest.raises(inbox_speed.SpeedError):
        inbox_speed.save_reply(w["board"], title="same", body="y")
    # Only the three placeholders are read; nothing else is evaluated.
    assert (
        inbox_speed.fill("{name} {0} {home.__class__} {board}", name="A", home="B", board="C")
        == "A {0} {home.__class__} C"
    )


# --- 4. Who is handling it --------------------------------------------------------------------


def test_claim_take_over_with_a_note_and_release(client, w, django_capture_on_commit_callbacks):
    email = mail()
    client.force_login(w["board"])
    client.post(reverse("inbox_claim", args=[email.pk]))
    assert inbox_speed.current_claim(email).actor == w["board"]
    assert events("inbox.claimed").exists()
    html = page(client, w["board"], reverse("inbox") + "?view=unsorted")
    assert f'data-testid="assigned-email-{email.pk}">You<' in html  # Assigned to (D200)
    html = page(client, w["manager"], reverse("inbox") + "?view=unsorted")
    assert f'data-testid="assigned-email-{email.pk}"><span class="muted">' not in html
    assert f'data-testid="claim-{email.pk}"' not in html
    # Taking over needs a note; the earlier holder is told (no text).
    client.force_login(w["manager"])
    client.post(reverse("inbox_claim", args=[email.pk]), {"note": ""})
    assert inbox_speed.current_claim(email).actor == w["board"]
    outbox.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        client.post(reverse("inbox_claim", args=[email.pk]), {"note": "Board asked me to"})
    current = inbox_speed.current_claim(email)
    assert current.actor == w["manager"] and current.kind == InboxActionKind.TAKE_OVER
    assert current.note == "Board asked me to"
    assert events("inbox.taken_over").exists()
    told = [m for m in outbox.outbox if "jane.board@example.com" in m.to]
    assert told and "Hello there" not in told[0].body and email.subject not in told[0].subject
    # Only the holder stops handling it.
    client.force_login(w["board"])
    client.post(reverse("inbox_release", args=[email.pk]))
    assert inbox_speed.current_claim(email).actor == w["manager"]
    client.force_login(w["manager"])
    client.post(reverse("inbox_release", args=[email.pk]))
    assert inbox_speed.current_claim(email) is None
    # Every step is a new row; none was changed.
    assert len(actions(email, InboxActionKind.CLAIM)) == 1
    assert len(actions(email, InboxActionKind.TAKE_OVER)) == 1
    assert len(actions(email, InboxActionKind.RELEASE)) == 1


def test_who_may_claim(client, w):
    email = mail()
    for who in ("auditor", "arc", "owner_a"):
        client.force_login(w[who])
        response = client.post(reverse("inbox_claim", args=[email.pk]))
        assert response.status_code in (403, 404), who
    assert inbox_speed.current_claim(email) is None
    # The auditor reads the Inbox but never sees claim buttons.
    html = page(client, w["auditor"], reverse("inbox") + "?view=unsorted")
    assert "I'll handle it" not in html


def test_own_household_email_is_refused_and_audited(client, w):
    email = mail(sender="pat@owners.example", people=[w["person_a"]])
    client.force_login(w["board_at_a"])
    client.post(reverse("inbox_claim", args=[email.pk]))
    client.post(reverse("inbox_snooze", args=[email.pk]), {"until": _days(3)})
    client.post(reverse("inbox_follow_up", args=[email.pk]), {"until": _days(3)})
    with system_access("t"):
        assert not InboxAction.objects.filter(email=email).exists()
    refusals = AuditEvent.objects.filter(action="policy.own_matter_refused")
    assert {e.metadata["action"] for e in refusals} >= {"claim", "snooze", "follow_up"}


def test_claim_covers_the_waiting_conversation(w):
    first = mail(
        sender="pat@else.example", sender_hash="pat", subject="Fence", message_id="a@mail.example"
    )
    reply = mail(
        sender="pat@else.example", sender_hash="pat", subject="Re: Fence", refs="a@mail.example"
    )
    unrelated = mail(sender="pat@else.example", sender_hash="pat", subject="Pool")
    inbox_speed.claim(reply, w["board"])
    held = inbox_speed.claims_for([first.pk, reply.pk, unrelated.pk])
    assert set(held) == {first.pk, reply.pk}


def test_count_chip_words_say_who_has_it(client, w):
    a, b, c = mail(), mail(), mail()
    inbox_speed.claim(a, w["board"])
    inbox_speed.claim(b, w["manager"])
    html = page(client, w["board"], reverse("inbox"))
    # D179: the one Inbox's chip also counts owner questions; the words are
    # about the email conversations.
    assert re.search(
        r'title="\d+ waiting: 1 yours, 1 handled by others, 1 nobody is handling"', html
    )
    assert (
        '<span class="sr-only">: 1 yours, 1 handled by others, 1 nobody is handling</span>' in html
    )
    assert c.pk


# --- 5. Conversations -------------------------------------------------------------------------


def _light(pk, mid, refs="", subject="S", sender="h", days=0, auth="checked"):
    at = timezone.now() - datetime.timedelta(days=days)
    return {
        "auth": auth,
        "pk": pk,
        "message_id": mid,
        "in_reply_to": refs,
        "subject": subject,
        "sender_hash": sender,
        "imported_at": at,
        "received_at": at,
    }


def test_grouping_by_headers_then_subject_and_sender():
    rows = [
        _light(1, "<a@x>", subject="Fence", days=3),
        _light(2, "<b@x>", "<a@x>", subject="Re: Fence", days=2),
        _light(3, "<c@x>", "<a@x> <b@x>", subject="RE: FW: fence", days=1),
        _light(4, "<d@x>", "", subject="Re: Fence"),  # no headers: same sender and subject
        _light(5, "<e@x>", "", subject="Re: Fence", sender="other"),  # another sender
        _light(6, "<f@x>", "<zzz@x>", subject="Pool"),
    ]
    groups = {tuple(sorted(g.ids)) for g in inbox_speed.group(rows)}
    assert groups == {(1, 2, 3, 4), (5,), (6,)}
    g = next(g for g in inbox_speed.group(rows) if 1 in g.ids)
    assert g.newest == 4 and g.count == 4 and g.value.startswith("4,")
    assert inbox_speed.subject_key("Re: Fwd:  The  Gate") == "the gate"
    assert not g.unchecked


def test_mail_the_server_could_not_check_never_joins_a_checked_row():
    """Aikido #50: a forged From with the resident's subject or message id,
    back-dated so the real email stays the row's face, is its own row, and a
    row holding any unchecked email shows "Not checked"."""
    rows = [
        _light(1, "<a@x>", subject="Fence", days=1),
        _light(2, "<f@x>", "<a@x>", subject="Re: Fence", days=9, auth="not_checked"),
        _light(3, "<g@x>", "", subject="Fence", days=8, auth="not_checked"),
    ]
    groups = {tuple(sorted(g.ids)): g for g in inbox_speed.group(rows)}
    assert set(groups) == {(1,), (2, 3)}
    assert not groups[(1,)].unchecked and groups[(2, 3)].unchecked


def test_the_list_shows_one_row_per_conversation_and_files_it_whole(client, w):
    first = mail(
        sender="x@else.example", sender_hash="x", subject="Fence", message_id="q@mail.example"
    )
    second = mail(
        sender="x@else.example", sender_hash="x", subject="Re: Fence", refs="q@mail.example"
    )
    html = page(client, w["board"], reverse("inbox") + "?view=unsorted")
    assert "2 emails" in html
    assert f'value="{second.pk},{first.pk}"' in html
    html = page(client, w["board"], reverse("inbox") + "?view=unsorted&group=0")
    assert "2 emails" not in html and f'value="{first.pk}"' in html
    # The email page lists the rest of its conversation.
    html = page(client, w["board"], reverse("inbox_email", args=[second.pk]))
    assert 'data-testid="inbox-conversation"' in html
    # Ticking the row files every email of it.
    tag = InboxTag.objects.get(name_key="maintenance")
    client.post(
        reverse("inbox_bulk"),
        {
            "step": "file_tags",
            "emails": f"{second.pk},{first.pk}",
            "tags": [tag.pk],
            "view": "unsorted",
        },
    )
    from comms.inbox import current_state

    assert current_state(first) == current_state(second) == InboxState.FILED


# --- 6. Snooze and follow-up ------------------------------------------------------------------


def _days(n):
    return (timezone.localdate() + datetime.timedelta(days=n)).isoformat()


def test_snooze_hides_until_the_date_then_my_items(client, w, monkeypatch):
    email = mail()
    client.force_login(w["board"])
    client.post(reverse("inbox_snooze", args=[email.pk]), {"until": _days(3), "note": "Call back"})
    assert events("inbox.snoozed").exists()
    assert not inbox_ui._waiting(w["board"]).filter(pk=email.pk).exists()
    html = page(client, w["board"], reverse("inbox") + "?view=snoozed")
    assert f'data-testid="snoozed-{email.pk}"' in html
    from core.my_items import inbox_waiting, items_for

    assert inbox_waiting(w["board"]) == 0
    assert not [i for i in items_for(w["board"]) if i.area == "Inbox"]
    # On the date: back for everyone, and in the setter's My items only.
    later = timezone.localdate() + datetime.timedelta(days=3)
    monkeypatch.setattr(inbox_speed, "_today", lambda: later)
    assert inbox_ui._waiting(w["manager"]).filter(pk=email.pk).exists()
    mine = [i for i in items_for(w["board"]) if i.area == "Inbox"]
    assert len(mine) == 1 and mine[0].title == "A snoozed email is back"
    assert not [i for i in items_for(w["board2"]) if i.area == "Inbox"]
    # "Done" takes it off My items and leaves it waiting.
    html = page(client, w["board"], reverse("inbox_email", args=[email.pk]))
    assert 'data-testid="returned-snooze"' in html
    client.post(reverse("inbox_unsnooze", args=[email.pk]))
    assert not [i for i in items_for(w["board"]) if i.area == "Inbox"]
    assert inbox_ui._waiting(w["board"]).filter(pk=email.pk).exists()
    # Snoozed again and back: filing it ends the reminder.
    inbox_speed.snooze(email, w["board"], timezone.localdate() + datetime.timedelta(days=5))
    monkeypatch.setattr(
        inbox_speed, "_today", lambda: timezone.localdate() + datetime.timedelta(days=6)
    )
    assert [i for i in items_for(w["board"]) if i.area == "Inbox"]
    inbox_ui.file_email(email, w["board"], tags=[InboxTag.objects.first()])
    assert not [i for i in items_for(w["board"]) if i.area == "Inbox"]


def test_unsnooze_and_snooze_limits(client, w):
    email = mail()
    client.force_login(w["board"])
    for bad in ("", "nonsense", _days(0), _days(-2), _days(400)):
        client.post(reverse("inbox_snooze", args=[email.pk]), {"until": bad})
    assert not actions(email, InboxActionKind.SNOOZE)
    client.post(reverse("inbox_snooze", args=[email.pk]), {"until": _days(2)})
    client.force_login(w["board2"])  # another board member may bring it back
    client.post(reverse("inbox_unsnooze", args=[email.pk]))
    assert inbox_ui._waiting(w["board"]).filter(pk=email.pk).exists()
    # A filed email is not snoozed.
    filed = mail()
    inbox_ui.file_email(filed, w["board"], tags=[InboxTag.objects.first()])
    with pytest.raises(inbox_speed.SpeedError):
        inbox_speed.snooze(filed, w["board"], _days(2))
    for who in ("auditor", "owner_a"):
        client.force_login(w[who])
        assert client.post(
            reverse("inbox_snooze", args=[email.pk]), {"until": _days(2)}
        ).status_code in (403, 404)


def test_follow_up_reminder_for_the_setter_only(client, w, monkeypatch):
    email = mail()
    client.force_login(w["manager"])
    client.post(reverse("inbox_follow_up", args=[email.pk]), {"until": _days(1), "note": "Chase"})
    reminder = actions(email, InboxActionKind.FOLLOW_UP)[0]
    assert reminder.actor == w["manager"] and reminder.note == "Chase"
    from core.my_items import items_for

    assert not [i for i in items_for(w["manager"]) if i.area == "Inbox"]
    monkeypatch.setattr(
        inbox_speed, "_today", lambda: timezone.localdate() + datetime.timedelta(days=1)
    )
    mine = [i for i in items_for(w["manager"]) if i.area == "Inbox"]
    assert len(mine) == 1 and "Chase" in mine[0].detail
    assert not [i for i in items_for(w["board"]) if i.area == "Inbox"]
    # Someone else cannot mark it done; the setter can.
    client.force_login(w["board"])
    response = client.post(reverse("inbox_follow_up_done", args=[email.pk, reminder.pk]))
    assert response.status_code == 404
    client.force_login(w["manager"])
    client.post(reverse("inbox_follow_up_done", args=[email.pk, reminder.pk]))
    assert not [i for i in items_for(w["manager"]) if i.area == "Inbox"]
    assert events("inbox.follow_up_done").exists()


def test_my_items_never_shows_an_email_out_of_scope(w, monkeypatch):
    arc_topic = InboxTopicAddress.objects.create(local_part="arc", kind=InboxTopicKind.ARC)
    arc_mail = mail(topic=arc_topic, hold=InboxHold.TOPIC)
    other = mail()
    inbox_speed.follow_up(arc_mail, w["arc"], _days(1))
    with pytest.raises(Exception):  # noqa: B017 (404 outside the ARC topic)
        inbox_ui.email_for(w["arc"], other.pk)
    monkeypatch.setattr(
        inbox_speed, "_today", lambda: timezone.localdate() + datetime.timedelta(days=1)
    )
    assert len(inbox_speed.my_items(w["arc"])) == 1
    # A reminder on an email outside their scope never shows (nor its subject).
    with system_access("t"):
        InboxAction.objects.create(
            email=other,
            kind=InboxActionKind.FOLLOW_UP,
            actor=w["arc"],
            until=timezone.localdate(),
        )
    assert len(inbox_speed.my_items(w["arc"])) == 1
    assert inbox_speed.my_items(w["owner_a"]) == []  # owners have no Inbox


# --- 7. Age colors ----------------------------------------------------------------------------


def test_age_text_always_comes_with_the_color():
    # Noon today, local: 40 x 24 h back from late evening crossed the end of
    # daylight time and read as 39 calendar days (failed on CI at 11:33 PM ET).
    today = timezone.localdate()
    now = timezone.make_aware(datetime.datetime.combine(today, datetime.time(12)))
    assert inbox_speed.age(now, 30, today).text == "New today"
    a = inbox_speed.age(now - datetime.timedelta(days=16), 30, today)
    assert (a.tone, a.level) == ("warning", "soon") and "answer soon" in a.text
    a = inbox_speed.age(now - datetime.timedelta(days=30), 30, today)
    assert a.tone == "danger" and "past the 30-day response time" in a.text
    a = inbox_speed.age(now - datetime.timedelta(days=40), None, today)
    assert a.tone == "neutral" and a.text == "Waiting 40 days"


def test_list_is_oldest_first_with_ages(client, w):
    from community.models import GoverningRule

    GoverningRule.objects.update_or_create(
        key="records.response_days", defaults={"value": "10", "citation": "Bylaws 1.1"}
    )
    new = mail(subject="Newest one")
    old = mail(subject="Oldest one", imported_days_ago=12)
    html = page(client, w["board"], reverse("inbox") + "?view=unsorted")
    assert html.index("Oldest one") < html.index("Newest one")
    # D200: the Waiting column, red with words past the reply time.
    assert f'class="wait-late" data-testid="wait-email-{old.pk}">12 days<' in html
    assert f'data-testid="late-email-{old.pk}">Late: past the 10-day reply time<' in html
    html = page(client, w["board"], reverse("inbox") + "?view=unsorted&sort=newest")
    assert html.index("Newest one") < html.index("Oldest one")
    assert new.pk


# --- 8. The daily Inbox email -----------------------------------------------------------------


def test_daily_email_counts_and_numbers_only(w, settings):
    mail(subject="Private subject", sender="secret.sender@else.example", imported_days_ago=5)
    claimed = mail(subject="Another private one")
    inbox_speed.claim(claimed, w["board2"])
    InboxDigestChoice.objects.create(user=w["board2"], daily=False)
    outbox.outbox.clear()
    sent = inbox_speed.send_daily()
    to = {addr for m in outbox.outbox for addr in m.to}
    assert "jane.board@example.com" in to and "lee@owners.example" in to
    assert "ken.board@example.com" not in to  # turned it off
    assert "mo.manager@example.com" not in to  # not a board member
    assert sent == len(outbox.outbox)
    body = next(m for m in outbox.outbox if "jane.board@example.com" in m.to).body
    assert "Waiting: 2" in body and "Email #" in body and "nobody yet" in body
    base = settings.PORTAL_BASE_URL.rstrip("/")
    assert base.startswith("http") and f"{base}/board/inbox/" in body  # absolute links
    for private in ("Private subject", "secret.sender", "Hello there", "Another private"):
        assert private not in body
    assert events("inbox.digest_sent").exists()


def test_daily_email_skips_empty_days_and_the_feature_off(w):
    from core.models import FeatureSetting

    outbox.outbox.clear()
    assert inbox_speed.send_daily() == 0
    mail()
    FeatureSetting.objects.filter(key="inbox").update(enabled=False)
    assert inbox_speed.send_daily() == 0
    assert outbox.outbox == []


def test_daily_email_choice_is_per_login(client, w):
    client.force_login(w["board"])
    html = page(client, w["board"], reverse("inbox"))
    assert 'data-testid="inbox-digest"' in html
    client.post(reverse("inbox_digest_choice"), {"daily": "0"})
    assert not inbox_speed.digest_on(w["board"]) and inbox_speed.digest_on(w["board2"])
    assert events("inbox.digest_choice").exists()
    client.force_login(w["manager"])
    assert client.post(reverse("inbox_digest_choice"), {"daily": "0"}).status_code == 403
    assert 'data-testid="inbox-digest"' not in page(client, w["manager"], reverse("inbox"))


def test_daily_email_goes_to_testers_only_on_a_test_system(w, settings):
    from comms import testmail
    from comms.models import Tester

    settings.SEED_DEMO_ALLOWED = True
    settings.DEPLOYMENT_STAGE = "poc"
    settings.EMAIL_BACKEND = testmail.BACKEND
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_REDIRECT_ALL_TO = "fallback-inbox@example.com"
    Tester.objects.create(email="jane.board@example.com")
    mail()
    outbox.outbox.clear()
    inbox_speed.send_daily()
    to = {addr for m in outbox.outbox for addr in m.to}
    assert to <= {"jane.board@example.com", "fallback-inbox@example.com"}
    assert "lee@owners.example" not in to


# --- Feature off and cross-owner access ---------------------------------------------------------


def test_feature_off_hides_every_new_page(client, w):
    from core.models import FeatureSetting

    email = mail()
    FeatureSetting.objects.filter(key="inbox").update(enabled=False)
    client.force_login(w["board"])
    for name, args in (
        ("inbox_claim", [email.pk]),
        ("inbox_snooze", [email.pk]),
        ("inbox_follow_up", [email.pk]),
        ("inbox_digest_choice", []),
        ("inbox_rule_create", []),
        ("inbox_reply_save", []),
    ):
        assert client.post(reverse(name, args=args), {}).status_code == 404, name


def test_an_arc_reviewer_cannot_reach_other_email(client, w):
    other = mail()
    client.force_login(w["arc"])
    for name in ("inbox_snooze", "inbox_follow_up", "inbox_unsnooze"):
        response = client.post(reverse(name, args=[other.pk]), {"until": _days(2)})
        assert response.status_code in (403, 404), name
    with system_access("t"):
        assert not InboxAction.objects.filter(email=other).exists()


# --- Review 0.74.0 (owner decisions S1-S3, fixes B1-B7, N1-N2) ----------------------------------


def test_a_reply_all_from_another_sender_gets_its_own_row(client, w):
    """S1 (owner: group only the same sender): a neighbor's Reply all keeps
    its own row, claim and checkbox; the email page still lists it."""
    first = mail(sender="pat@owners.example", sender_hash="pat", message_id="m1@mail.example")
    neighbor = mail(
        sender="sam@owners.example", sender_hash="sam", subject="Re: Hi", refs="m1@mail.example"
    )
    groups = {
        tuple(sorted(g.ids))
        for g in inbox_speed.group(inbox_ui.visible_emails(w["board"]).values(*inbox_speed.LIGHT))
    }
    assert (first.pk,) in groups and (neighbor.pk,) in groups
    html = page(client, w["board"], reverse("inbox") + "?view=unsorted")
    assert "2 emails" not in html
    assert f'value="{first.pk}"' in html and f'value="{neighbor.pk}"' in html
    # Listed as the same conversation on the page, but a claim covers one sender.
    assert [e.pk for e in inbox_speed.conversation_of(first, w["board"])] == [neighbor.pk]
    inbox_speed.claim(first, w["board"])
    assert set(inbox_speed.claims_for([first.pk, neighbor.pk])) == {first.pk}


def test_the_earlier_email_of_a_reply_is_found(w):
    """B2: message ids are stored without brackets, as the parser stores them."""
    first = mail(sender_hash="x", message_id="root@mail.example", subject="Fence")
    reply = mail(sender_hash="x", subject="Re: Fence", refs="root@mail.example")
    assert [e.pk for e in inbox_speed.conversation_of(reply, w["board"])] == [first.pk]


def test_snooze_and_reminder_notes_show_to_their_writer_only(client, w):
    """S2 (owner: only the person who wrote it); a take-over note is shared."""
    email = mail()
    inbox_speed.snooze(email, w["board"], _days(3), note="Private snooze words")
    inbox_speed.follow_up(email, w["board"], _days(2), note="Private reminder words")
    inbox_speed.claim(email, w["board2"])
    inbox_speed.claim(email, w["manager"], note="Shared take-over words")
    mine = page(client, w["board"], reverse("inbox_email", args=[email.pk]))
    assert "Private snooze words" in mine and "Private reminder words" in mine
    for who in ("board2", "manager", "auditor"):
        html = page(client, w[who], reverse("inbox_email", args=[email.pk]))
        assert "Private snooze words" not in html and "Private reminder words" not in html, who
        assert "Shared take-over words" in html, who
        if who != "auditor":
            assert "Snoozed until" in html


def test_arc_reviewers_set_reminders_but_never_snooze(client, w):
    """S3 (owner: board and manager only)."""
    topic = InboxTopicAddress.objects.create(local_part="arc", kind=InboxTopicKind.ARC)
    email = mail(topic=topic, hold=InboxHold.TOPIC)
    client.force_login(w["arc"])
    assert (
        client.post(reverse("inbox_snooze", args=[email.pk]), {"until": _days(2)}).status_code
        == 403
    )
    client.post(reverse("inbox_follow_up", args=[email.pk]), {"until": _days(2)})
    assert actions(email, InboxActionKind.FOLLOW_UP)
    html = page(client, w["arc"], reverse("inbox_email", args=[email.pk]))
    assert 'data-testid="inbox-snooze"' not in html and 'data-testid="inbox-follow-up"' in html


def test_the_take_over_email_carries_an_absolute_link(
    w, settings, django_capture_on_commit_callbacks
):
    """B3."""
    email = mail()
    inbox_speed.claim(email, w["board"])
    outbox.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        inbox_speed.claim(email, w["manager"], note="Covering this week")
    body = next(m for m in outbox.outbox if "jane.board@example.com" in m.to).body
    assert f"{settings.PORTAL_BASE_URL.rstrip('/')}/board/inbox/{email.pk}/" in body


def test_filed_shows_each_email_and_a_capped_grouping_says_so(client, w, monkeypatch):
    """B4."""
    a = mail(sender_hash="z", message_id="f1@mail.example", subject="Fence")
    b = mail(sender_hash="z", subject="Re: Fence", refs="f1@mail.example")
    tag = InboxTag.objects.first()
    for e in (a, b):
        inbox_ui.file_email(e, w["board"], tags=[tag])
    html = page(client, w["board"], reverse("inbox") + "?view=filed")
    assert "2 emails" not in html
    html = page(client, w["board"], reverse("inbox") + "?view=filed&group=1")
    assert "2 emails" in html
    mail(), mail()
    monkeypatch.setattr(inbox_speed, "GROUP_ROWS_MAX", 1)
    html = page(client, w["board"], reverse("inbox") + "?view=unsorted")
    assert 'data-testid="inbox-capped"' in html


def test_rules_suggest_only_items_with_a_thread(w):
    """B5."""
    from operations.models import Vendor

    with system_access("t"):
        vendor = Vendor.objects.first()
    if vendor is not None:
        with pytest.raises(inbox_speed.SpeedError):
            inbox_speed.create_rule(
                w["board"], name="V", match="subject", value="pool", item=f"vendor:{vendor.pk}"
            )
    with pytest.raises(inbox_speed.SpeedError):
        inbox_speed.create_rule(
            w["board"], name="V", match="subject", value="pool", item="vendor:1"
        )


def test_my_items_reads_nothing_with_the_feature_off(w, monkeypatch):
    """B6."""
    from core.models import FeatureSetting

    email = mail()
    inbox_speed.follow_up(email, w["board"], _days(1))
    monkeypatch.setattr(
        inbox_speed, "_today", lambda: timezone.localdate() + datetime.timedelta(days=1)
    )
    assert inbox_speed.my_items(w["board"])
    FeatureSetting.objects.filter(key="inbox").update(enabled=False)
    assert inbox_speed.my_items(w["board"]) == []


def test_ending_a_snooze(w, monkeypatch):
    """B7: the snoozer or a board member while it is snoozed; its setter
    only once it came back; never on one's own household."""
    email = mail()
    inbox_speed.snooze(email, w["manager"], _days(2))
    inbox_speed.end_snooze(email, w["board"])  # a board member
    inbox_speed.snooze(email, w["board"], _days(2))
    with pytest.raises(inbox_speed.SpeedError):
        inbox_speed.end_snooze(email, w["manager"])  # not the snoozer, not board
    monkeypatch.setattr(
        inbox_speed, "_today", lambda: timezone.localdate() + datetime.timedelta(days=2)
    )
    with pytest.raises(inbox_speed.SpeedError):
        inbox_speed.end_snooze(email, w["board2"])  # came back: setter only
    inbox_speed.end_snooze(email, w["board"])
    own = mail(sender="pat@owners.example", people=[w["person_a"]])
    with system_access("t"):
        InboxAction.objects.create(
            email=own, kind=InboxActionKind.SNOOZE, actor=w["board"], until=_date_in(5)
        )
    with pytest.raises(inbox_speed.SpeedError):
        inbox_speed.end_snooze(own, w["board_at_a"])


def _date_in(n):
    return timezone.localdate() + datetime.timedelta(days=n)


def test_placeholders_are_filled_once():
    """N1."""
    assert inbox_speed.fill("{name} at {home}", name="A {home}", home="1 Way", board="") == (
        "A {home} at 1 Way"
    )


def test_a_saved_reply_fills_only_its_own_threads_box(client, w):
    """N2."""
    reply = InboxSavedReply.objects.create(title="T", title_key="t", body="Filled text")
    url = reverse("request_detail", args=[w["req_a"].pk])
    other = f"?saved_reply={reply.pk}&for=request-{w['req_b'].pk}"
    assert "Filled text</textarea>" not in page(client, w["board"], url + other)
    mine = f"?saved_reply={reply.pk}&for=request-{w['req_a'].pk}"
    assert "Filled text</textarea>" in page(client, w["board"], url + mine)


def test_bulk_file_under_refuses_each_own_household_email(client, w):
    """D65: filing several emails at once refuses each email from the filer's
    own household (audited) and files the rest."""
    own = mail(sender="pat@owners.example", people=[w["person_a"]])
    other = mail()
    client.force_login(w["board_at_a"])
    client.post(
        reverse("inbox_bulk"),
        {
            "step": "file",
            "emails": [own.pk, other.pk],
            "item": f"request:{w['req_b'].pk}",
            "view": "unsorted",
        },
    )
    from comms.inbox import current_state

    assert current_state(own) == InboxState.INBOX
    assert current_state(other) == InboxState.ON_THREAD
    refusals = AuditEvent.objects.filter(action="policy.own_matter_refused")
    assert any(e.metadata.get("action") == "file_under" for e in refusals)
