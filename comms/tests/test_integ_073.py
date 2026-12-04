"""0.73.0 integration: chat grouping (inbox UX) meets Anonymous mode and
outside writers (multi-reply), and bulk "File under..." meets outside reply
codes. Fictional data only.

- A name line under a label that hides the writer ("Another Homeowner")
  never groups: grouping would tell the reader two messages share a writer,
  and keeping them apart only when the writers differ would tell the reverse.
- Bulk File under... files mail the server could not check as the actor's
  internal note, even when it came to an outside reply code from that code's
  own address (owner 2026-12-04, review F1)."""

from __future__ import annotations

import pytest
from django.core import mail  # noqa: F401 (outbox used by the imported fixture)

from comms import inbox_filing, inbox_tags, thread_anonymity, threads
from comms.models import InboundEmail, InboxHold, ThreadMessage
from comms.tests.test_inbox_receiving import setup  # noqa: F401 (the fixture)
from comms.tests.test_thread_people import (  # noqa: F401 (the fixture)
    OUTSIDE,
    _code,
    _outside_reply,
    _page,
    _reply,
    w,
)
from community.tests.factories import make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db


def _bylines(ctx, viewer):
    req = ctx["req"]
    acc = threads.access("request", req, viewer)
    rows = thread_anonymity.rows_for("request", req.pk)
    entries = [
        (m, threads.byline(m, viewer, acc, rows))
        for m in threads.messages_for("request", req, viewer)
    ]
    threads.group_bylines(entries)
    return {m.body: by for m, by in entries}


@pytest.fixture
def three_homeowners(w, django_capture_on_commit_callbacks):  # noqa: F811
    """The item's owner, a neighbor and a third homeowner on one thread."""
    third = make_member()
    with system_access("test"):
        third.person.display_name = "Robin Thistle"  # fictional
        third.person.save()
    w["third"] = third
    with django_capture_on_commit_callbacks(execute=True):
        _reply(w, body="Board asks everyone.", people=[w["other"].person, third.person])
    return w


def test_named_homeowners_still_group_when_anonymous_mode_is_off(three_homeowners):
    """The control: without Anonymous mode a homeowner's two quick messages
    share one name line, so the next test proves the rule, not a no-op."""
    w = three_homeowners  # noqa: F811
    threads.post("request", w["req"], body="Neighbor one", actor=w["other"])
    threads.post("request", w["req"], body="Neighbor two", actor=w["other"])
    by = _bylines(w, w["owner"])
    assert by["Neighbor one"]["who"] == by["Neighbor two"]["who"] != "Another Homeowner"
    assert by["Neighbor two"]["grouped"] is True


def test_another_homeowner_lines_never_group_or_ungroup_by_writer(client, three_homeowners):
    w = three_homeowners  # noqa: F811
    thread_anonymity.turn_on("request", w["req"], actor=w["board"])
    # The same hidden writer twice, then a different hidden writer: the owner
    # must not be able to tell these apart from the name lines.
    threads.post("request", w["req"], body="Hidden A1", actor=w["other"])
    threads.post("request", w["req"], body="Hidden A2", actor=w["other"])
    threads.post("request", w["req"], body="Hidden B1", actor=w["third"])
    by = _bylines(w, w["owner"])
    for body in ("Hidden A1", "Hidden A2", "Hidden B1"):
        assert by[body]["who"] == "Another Homeowner"
        assert by[body]["anonymous"] is True
        assert by[body]["grouped"] is False
    # On the page every one of them keeps a visible name line.
    page = _page(client, w["owner"], w["req"])
    assert "Robin Thistle" not in page
    for m in ThreadMessage.objects.filter(body__startswith="Hidden "):
        start = page.index(f'id="msg-{m.pk}"')
        head = page[start : page.index("</div>", start)]
        assert "sr-only" not in head.split("thread-who")[0]
    # The board side sees names, and there the same writer still groups.
    board = _bylines(w, w["board"])
    assert board["Hidden A2"]["grouped"] is True
    assert board["Hidden B1"]["grouped"] is False


def test_a_hidden_writer_never_groups_into_the_viewers_own_line(three_homeowners):
    w = three_homeowners  # noqa: F811
    thread_anonymity.turn_on("request", w["req"], actor=w["board"])
    threads.post("request", w["req"], body="Mine first", actor=w["other"])
    threads.post("request", w["req"], body="Hidden next", actor=w["third"])
    by = _bylines(w, w["other"])
    assert by["Mine first"]["who"] == "You"
    assert by["Hidden next"]["who"] == "Another Homeowner"
    assert by["Hidden next"]["grouped"] is False


def test_bulk_file_under_files_an_unchecked_outside_reply_as_a_board_note(
    w,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    with django_capture_on_commit_callbacks(execute=True):
        _reply(w, outside=OUTSIDE, outside_name="Fence crew")
    code = _code(w)
    email = _outside_reply(w, code, auth="fail", body="Unchecked outside 4471")
    assert email.hold == InboxHold.NOT_CHECKED and email.outside_code_id == code.pk
    tag, _ = inbox_tags.create_tag("Contractors", w["board"])
    with system_access("test"):
        emails = InboundEmail.objects.filter(pk=email.pk)
    _item, results = inbox_filing.file_under(
        emails, w["board"], kind="request", subject_id=w["req"].pk, tags=[tag]
    )
    assert [r.ok for r in results] == [True]
    with system_access("test"):
        message = ThreadMessage.objects.get(inbound_email=email)
    assert message.internal and message.author_id == w["board"].pk
    assert message.outside_code_id is None
    # Never shown to the owner side.
    assert "Unchecked outside 4471" not in str(
        [m.body for m in threads.messages_for("request", w["req"], w["owner"])]
    )
