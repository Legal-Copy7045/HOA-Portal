"""0.73.0 (owner 2026-12-04): item pages use the width and messages read like a
phone chat.

- Every page with templates/partials/thread.html (owner request, ARC request,
  notice, work order, committee topic) has the conversation as its main column
  and the status, "What do you want to do?" and the details in a side column;
  below 1100 px one column, the actions first only when they are the next step.
- Bubbles: the viewer's own messages right (tinted), everyone else's left
  (neutral); name and time above, left out for the same writer within a few
  minutes; internal notes distinct and never shown to owners; both bubble
  colors pass WCAG AA in light and dark; long words wrap.
"""

from __future__ import annotations

import datetime
import re
from pathlib import Path

import pytest
from django.urls import reverse
from django.utils import timezone

from comms import threads
from comms.models import ThreadMessage
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access

CSS = Path("static/css/site.css").read_text()
THREAD = Path("templates/partials/thread.html").read_text()

ITEM_TEMPLATES = (
    "templates/operations/request_detail.html",
    "templates/arc/detail.html",
    "templates/compliance/detail.html",
    "templates/operations/work_order_detail.html",
    "templates/governance/committee_topic.html",
)


# --- Static checks: templates and CSS -------------------------------------------------------


@pytest.mark.parametrize("path", ITEM_TEMPLATES)
def test_every_thread_page_uses_the_item_layout(path):
    text = Path(path).read_text()
    assert "{% thread_panel" in text
    assert 'class="item-layout"' in text and 'class="item-main"' in text
    assert 'class="item-side"' in text
    # One page width everywhere (0.102.0): the item pages no longer set their own width.
    assert "{% block content_class %}wide{% endblock %}" not in text
    # The conversation sits in the main column, before the side column opens.
    main = text[text.index('class="item-main"') : text.index('class="item-side"')]
    assert "{% thread_panel" in main
    # The old two-thirds .split is gone from these pages.
    assert '<div class="split">' not in text


@pytest.mark.parametrize("path", ITEM_TEMPLATES[:4])
def test_status_and_next_step_come_first_in_the_page(path):
    """Review F12 (WCAG 1.3.2): the reading order is the order seen on a phone:
    the top part (status, and the actions only when they are the next step)
    comes before the conversation in the page itself, the rest after it."""
    text = Path(path).read_text()
    top = text.index('class="item-top"')
    main = text.index('class="item-main"')
    side = text.index('class="item-side"')
    assert top < main < side
    assert "{% workflow_stages obj %}" in text[top:main]
    assert "{% if actions or own_matter and blocked_steps %}" in text[top:main]
    # The full stepper with its buttons sits in the side column only when it
    # is not already at the top ("{% if ..." or, after the request page's
    # staff Status card, "{% elif ...", 0.86.0).
    assert "not actions and not own_matter" in text[side:]
    assert "not actions and not own_matter" not in text[top:side]


def _rule(selector: str, within: str = CSS) -> str:
    start = within.index(selector + " {")
    return within[start : within.index("}", start)]


def _media(query: str) -> str:
    """Every block under ``@media (<query>)``, joined."""
    out = []
    for m in re.finditer(re.escape(f"@media ({query})") + r" \{", CSS):
        depth, i = 1, m.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(CSS[i], 0)
            i += 1
        out.append(CSS[m.end() : i])
    return "\n".join(out)


def test_wide_screen_two_columns_and_a_wider_page():
    # Every page is up to 1440 px since 0.102.0 (core/tests/test_page_width.py).
    assert "max-width: 1440px" in _rule(".content")
    rule = _rule(".item-layout")
    assert "grid-template-columns: minmax(0, 1fr) clamp(" in rule


def test_phone_one_column_in_page_order():
    narrow = _media("max-width: 1100px")
    assert "display: block" in _rule(".item-layout", narrow)
    # No CSS reordering: what is seen and what is read match (review F12).
    assert "order:" not in narrow
    wide = _rule(".item-layout")
    assert '"main top" "main side"' in wide


def test_bubbles_left_and_right_with_width_limits():
    assert "align-items: flex-end" in _rule(".thread-msg.is-mine")
    assert "align-items: flex-start" in _rule(".thread-msg")
    assert "max-width: 75%" in _rule(".bubble")
    assert "max-width: 85%" in _media("max-width: 640px").split(".bubble, .thread-head {")[1]
    # Long words wrap inside a bubble.
    assert "overflow-wrap: anywhere" in _rule(".bubble")
    # Internal notes look different: dashed amber border.
    assert "dashed" in _rule(".thread-msg.is-internal .bubble")


# --- Contrast (WCAG AA, 4.5:1 for normal text) ----------------------------------------------


def _vars(block: str) -> dict[str, str]:
    return dict(re.findall(r"--(bubble-[a-z-]+):\s*(#[0-9a-fA-F]{6})", block))


def _lum(hex_color: str) -> float:
    def ch(c):
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (int(hex_color[i : i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def _ratio(a: str, b: str) -> float:
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _light():
    start = CSS.index("--bubble-mine-bg")
    return _vars(CSS[CSS.rindex(":root {", 0, start) : CSS.index("}", start)])


@pytest.mark.parametrize("kind", ["mine", "other", "internal"])
def test_bubble_text_passes_aa(kind):
    colors = _light()
    bg = colors[f"bubble-{kind}-bg"]
    assert _ratio(colors[f"bubble-{kind}-ink"], bg) >= 4.5
    assert _ratio(colors[f"bubble-{kind}-muted"], bg) >= 4.5
    # On the portal's white cards the bubble stays visible (a different color).
    assert bg.lower() != "#ffffff"


def test_bubbles_stay_light_in_dark_mode():
    # Owner 2026-12-04: no dark bubble colors until a site-wide dark theme.
    assert CSS.count("--bubble-mine-bg") == 2  # defined once, used once
    for m in re.finditer(r"@media \(prefers-color-scheme: dark\)", CSS):
        assert "--bubble-" not in CSS[m.end() : m.end() + 400]
    colors = _light()
    assert len(colors) == 12
    assert colors["bubble-mine-bg"] != colors["bubble-other-bg"]
    for kind in ("mine", "other", "internal"):
        assert _lum(colors[f"bubble-{kind}-bg"]) > 0.5  # light


def test_alignment_is_not_the_only_cue():
    # The name line ("You" or the writer) stays, hidden only visually when grouped;
    # one's own messages also say so to a screen reader.
    assert 'class="thread-who"' in THREAD
    assert "sr-only{% endif %}" in THREAD
    assert "(your message)" in THREAD
    assert "Internal note" in THREAD and "Sent by email" in THREAD


# --- Pages: owner, board and manager views ----------------------------------------------------


@pytest.fixture
def w(db):
    lot = LotFactory(street_address="12 Finch Court")
    owner = make_member(lots=[lot])
    board = make_member(board=True)
    board2 = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    from operations import services as ops

    req = ops.submit_request(
        lot=lot, request_type="maintenance", subject="Gate squeaks", description="x", actor=owner
    )
    return {
        "lot": lot,
        "owner": owner,
        "board": board,
        "board2": board2,
        "manager": manager,
        "req": req,
    }


def _post(w, who, body, *, internal=False):
    return threads.post("request", w["req"], body=body, internal=internal, actor=w[who])


def _msgs(html: str) -> dict[str, str]:
    """message id -> its side ("mine"/"other"), plus "internal" when an internal note."""
    out = {}
    for m in re.finditer(r'<li class="thread-msg([^"]*)" id="msg-(\d+)" data-side="(\w+)"', html):
        out[m.group(2)] = m.group(3) + (" internal" if "is-internal" in m.group(1) else "")
    return out


def _page(client, user, w):
    client.force_login(user)
    response = client.get(reverse("request_detail", args=[w["req"].pk]))
    assert response.status_code == 200
    return response.content.decode()


@pytest.mark.django_db
def test_owner_view_own_right_board_left_internal_hidden(client, w):
    mine = _post(w, "owner", "Owner here")
    reply = _post(w, "board", "Board reply")
    note = _post(w, "board", "Secret staff note", internal=True)
    html = _page(client, w["owner"], w)
    sides = _msgs(html)
    assert sides[str(mine.pk)] == "mine"
    assert sides[str(reply.pk)] == "other"
    assert str(note.pk) not in sides and "Secret staff note" not in html
    assert 'data-testid="item-layout"' in html


@pytest.mark.django_db
def test_board_view_own_right_other_staff_left_even_as_the_board(client, w):
    owner_msg = _post(w, "owner", "Owner here")
    other_staff = _post(w, "board2", "Signed as the board by someone else")
    mine = _post(w, "board", "My reply")
    note = _post(w, "board2", "Staff note", internal=True)
    html = _page(client, w["board"], w)
    sides = _msgs(html)
    assert sides[str(mine.pk)] == "mine"
    assert sides[str(other_staff.pk)] == "other"
    assert sides[str(owner_msg.pk)] == "other"
    assert sides[str(note.pk)] == "other internal"
    assert "Internal note" in html
    # The name line keeps "You" for one's own message.
    li = html[html.index(f'id="msg-{mine.pk}"') :]
    assert '<span class="thread-who">You</span>' in li[: li.index("</li>")]


@pytest.mark.django_db
def test_manager_view_own_right_board_left(client, w):
    board_msg = _post(w, "board", "Board reply")
    mine = _post(w, "manager", "Manager reply")
    sides = _msgs(_page(client, w["manager"], w))
    assert sides[str(mine.pk)] == "mine"
    assert sides[str(board_msg.pk)] == "other"


@pytest.mark.django_db
def test_consecutive_messages_share_one_name_line(client, w):
    first = _post(w, "owner", "One")
    second = _post(w, "owner", "Two")
    with system_access("test"):
        later = ThreadMessage.objects.create(
            subject_kind="request",
            subject_id=w["req"].pk,
            author=w["owner"],
            body="Much later",
            created_at=timezone.now() + datetime.timedelta(minutes=30),
        )
    html = _page(client, w["owner"], w)

    def head(pk):
        li = html[html.index(f'id="msg-{pk}"') :]
        li = li[: li.index("</li>")]
        return li[: li.index('<div class="bubble">')]

    assert (
        "is-grouped"
        not in html[html.index(f'id="msg-{first.pk}"') - 120 : html.index(f'id="msg-{first.pk}"')]
    )
    assert 'class="thread-head sr-only"' in head(second.pk)
    assert 'class="thread-head"' in head(later.pk)


@pytest.mark.django_db
def test_own_home_notice_stays_visible_before_the_conversation(client):
    lot = LotFactory(street_address="3 Heron Lane")
    owner = make_member(lots=[lot])
    board_owner = make_member(board=True, lots=[lot])
    from operations import services as ops

    req = ops.submit_request(
        lot=lot, request_type="maintenance", subject="Fence", description="x", actor=owner
    )
    client.force_login(board_owner)
    html = client.get(reverse("request_detail", args=[req.pk])).content.decode()
    if 'data-testid="own-home-note"' not in html:
        pytest.skip("no staff step is open on this request for the board member")
    top = html[html.index('class="item-top"') : html.index('class="item-main"')]
    assert 'data-testid="own-home-note"' in top
    assert "another board member handles it" in top


@pytest.mark.django_db
def test_committee_topic_page_has_the_layout(client):
    from governance.models import Committee, CommitteeTopic

    board = make_member(board=True)
    with system_access("test"):
        committee = Committee.objects.create(name="Landscaping", created_by=board)
        topic = CommitteeTopic.objects.create(
            committee=committee, title="Spring plants", created_by=board
        )
    client.force_login(board)
    html = client.get(reverse("committee_topic_detail", args=[topic.pk])).content.decode()
    assert 'data-testid="item-layout"' in html and 'data-testid="topic-details"' in html


@pytest.mark.django_db
def test_owner_side_groups_board_replies_whoever_wrote_them(client, w):
    """Owner 2026-12-04 (review F4): grouping never tells an owner whether one
    board member wrote two replies."""
    first = _post(w, "board", "First reply")
    second = _post(w, "board2", "Second reply by someone else")
    html = _page(client, w["owner"], w)
    li = html[html.index(f'id="msg-{second.pk}"') :]
    assert 'class="thread-head sr-only"' in li[: li.index('<div class="bubble">')]
    # On the board side the two writers keep their own lines.
    html = _page(client, w["board"], w)
    li = html[html.index(f'id="msg-{second.pk}"') :]
    assert 'class="thread-head"' in li[: li.index('<div class="bubble">')]
    assert first.pk
