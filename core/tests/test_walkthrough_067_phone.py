"""Phone layout fixes from the 0.66.1 walkthrough (WP-HOME-018, WP-BOARD-001,
WP-BOARD-002, WD-HOME-027, WP-BOARD-015, WP-BOARD-019, WP-BOARD-027,
WP-HOME-015). Layout itself is checked in a browser by the walkthrough; these
tests pin the shared CSS rules and the markup they rely on."""

import re
from pathlib import Path

import pytest
from django.conf import settings as dj_settings
from django.urls import reverse

from arc import signoffs
from arc.models import SignoffRequest, SignoffState
from arc.tests import test_signoffs
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access
from core.tests import test_decisions_page

pytestmark = pytest.mark.django_db

CSS = (Path(dj_settings.BASE_DIR) / "static" / "css" / "site.css").read_text()
BLOCK = CSS[
    CSS.index("Phone layout fixes (walkthrough 0.66.1") : CSS.index("end phone layout fixes")
]

w = test_signoffs.w  # the ARC request with two neighbors (shared fixture)


# --- Rows never squeeze their text to a word or a letter per line ----------------------------


def test_a_list_rows_text_keeps_its_width_and_the_rest_wraps_below_on_a_phone():
    assert "@media (max-width: 640px)" in BLOCK
    assert re.search(r"\.list > li:has\(> \.grow\) \{ flex-wrap: wrap;", BLOCK)
    assert re.search(r"\.list > li > \.grow \{ min-width: min\(12rem, 100%\);", BLOCK)
    # A badge keeps the row's width at most and moves to its own line (it
    # never wraps inside, owner 2026-12-09).
    assert re.search(r"\.list > li > \.status, \.list > li > \.badge \{ max-width: 100%;", BLOCK)


def _answered(w, capture, manager):
    test_signoffs._send(w, capture)
    with system_access("t"):
        rows = list(SignoffRequest.objects.filter(arc_request=w["req"]))
    for s in rows:
        signoffs.respond(
            s,
            position=SignoffState.ACKNOWLEDGED,
            signer_name="Robin Signer (demo)",
            channel="paper",
            actor=manager,
        )
    return rows


@pytest.mark.parametrize("who", ["board", "applicant"])
def test_each_neighbor_is_one_card_without_repeating_itself(
    client, w, who, django_capture_on_commit_callbacks
):
    rows = _answered(w, django_capture_on_commit_callbacks, make_member(roles=[Role.MANAGER]))
    client.force_login(w[who])
    page = client.get(reverse("arc_detail", args=[w["req"].pk])).content.decode()
    section = page[page.index('id="signoffs"') : page.index("Print a paper form")]
    cards = section.split('data-testid="signoff-row"')[1:]
    assert len(cards) == len(rows) == 2
    for card in cards:
        # The outcome once (the badge, inside the text column), with its date.
        assert card.count("Acknowledged on paper") == 1
        assert 'class="grow"' in card and card.index('class="grow"') < card.index("status tone-")
        assert 'data-testid="signoff-date"' in card
        # Who signed and in what capacity (D142, kept), without the channel
        # repeated ("signed paper form (entered by staff)") or a "neighbor" tag.
        assert "Signed by" in card and "Robin Signer (demo), Neighbor at" in card
        assert "entered by staff" not in card and "· neighbor" not in card
    # Only the counts that are not zero.
    assert "2 acknowledged on paper" in section
    assert "0 no objection" not in section and "0 waiting" not in section


def test_a_portal_answer_names_how_and_the_signers_capacity(
    client, w, django_capture_on_commit_callbacks
):
    test_signoffs._send(w, django_capture_on_commit_callbacks)
    with system_access("t"):
        signoff = SignoffRequest.objects.get(arc_request=w["req"], lot=w["portal_lot"])
    signoffs.respond(
        signoff,
        position=SignoffState.APPROVED,
        signer_name="Nina",
        channel="portal",
        actor=w["neighbor"],
    )
    client.force_login(w["board"])
    page = client.get(reverse("arc_detail", args=[w["req"].pk])).content.decode()
    assert "in the portal" in page and f"Owner of {w['portal_lot'].label}" in page
    assert "1 no objection" in page and "1 waiting" in page


def test_another_owner_still_cannot_open_the_request(client, w, django_capture_on_commit_callbacks):
    _answered(w, django_capture_on_commit_callbacks, make_member(roles=[Role.MANAGER]))
    client.force_login(make_member(lots=[LotFactory()]))
    assert client.get(reverse("arc_detail", args=[w["req"].pk])).status_code == 404


# --- Decisions waiting for you: the sign-in reset card ---------------------------------------


def test_the_sign_in_reset_card_puts_its_buttons_under_the_text(client, settings):
    data = test_decisions_page.w.__wrapped__(settings)
    client.force_login(data["b2"])
    page = client.get(reverse("decisions")).content.decode()
    row = page[page.index('data-testid="decision-single-mfa_reset"') :]
    row = row[: row.index("</li>")]
    assert row.index('class="grow"') < row.index('class="row-actions"')
    assert "identity checked: in person" in row
    # The page title is only the title (no markup was left inside it).
    title = re.search(r"<title>(.*?)</title>", page, re.S).group(1)
    assert "<" not in title and "Decisions waiting for you" in title
    assert re.search(r"\.list > li > \.row-actions \{ flex: 1 1 100%;", BLOCK)


@pytest.mark.parametrize("who", ["owner", "manager"])
def test_only_the_board_opens_decisions(client, settings, who):
    data = test_decisions_page.w.__wrapped__(settings)
    client.force_login(data[who])
    assert client.get(reverse("decisions")).status_code == 403


# --- Record payments: the buttons at the end, a real placeholder -----------------------------


@pytest.mark.parametrize("who", ["board", "manager"])
def test_record_payments_buttons_sit_at_the_end_of_the_form(client, who):
    user = make_member(board=True) if who == "board" else make_member(roles=[Role.MANAGER])
    client.force_login(user)
    page = client.get(reverse("record_payments")).content.decode()
    form = page[page.index('<form method="post" novalidate>') :]
    assert 'class="save-bar"' not in form
    actions = form.index('data-testid="record-payments-actions"')
    assert form.rindex("data-batch-row") < actions < form.index("</form>")
    assert 'placeholder="Amount"' in form and 'placeholder="75.00"' not in form


def test_an_owner_cannot_open_record_payments(client):
    client.force_login(make_member(lots=[LotFactory()]))
    assert client.get(reverse("record_payments")).status_code == 403


# --- Tap targets and the tab bar --------------------------------------------------------------


def test_small_text_controls_are_44px_on_a_phone():
    for sel in (
        ".step-links a",
        ".step-links button.link",
        ".need-text .step-links button.link",
        "a.owner-balance-line",
    ):
        assert sel in BLOCK, sel
    assert "min-width: 44px; min-height: 44px" in BLOCK


def test_explained_words_get_a_40px_tap_area_without_moving_the_text():
    rule = re.search(r"\.explain-term \{([^}]*)\}", BLOCK).group(1)
    pad = re.search(r"padding: (\d+)px (\d+)px", rule)
    margin = re.search(r"margin: -(\d+)px -(\d+)px", rule)
    # The padding is taken back by the margin: the line spacing is unchanged.
    assert pad and margin and pad.groups() == margin.groups()
    # A 26 px line plus the padding reaches 40 px; the tint stays on the word.
    assert 26 + 2 * int(pad.group(1)) >= 44
    assert "min-width: 40px" in rule and "background-clip: content-box" in rule


def test_every_page_clears_the_tab_bar_and_the_safe_area():
    pad = re.search(r"\.shell:has\(\.tabbar\) \.content \{([^}]*)\}", CSS).group(1)
    assert "var(--tabbar-h)" in pad and "env(safe-area-inset-bottom)" in pad
