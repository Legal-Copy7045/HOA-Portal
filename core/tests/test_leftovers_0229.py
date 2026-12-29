"""Small points left open by earlier reviews (#692 to #722, #830). Fictional data only."""

from __future__ import annotations

import datetime
import re
from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from community.models import Account, Role
from community.tests.factories import LotFactory, make_member
from governance import services as governance
from operations import services as operations
from operations.models import ExpenseCategory, Vendor

pytestmark = pytest.mark.django_db
BASE = Path(settings.BASE_DIR)


def shown_texts():
    """What a person reads: templates, guides, how-tos and the manual, without comments
    and a how-to's search words."""
    for folder, kind in (
        ("templates", "*.html"),
        ("community/guide_files", "*.txt"),
        ("community/howto_files", "*.txt"),
        ("docs/manual", "*.md"),
    ):
        for path in sorted((BASE / folder).rglob(kind)):
            text = path.read_text(encoding="utf-8")
            text = re.sub(r"\{#.*?#\}", "", text, flags=re.S)
            yield path, re.sub(r"(?m)^words: .*$", "", text)
    for name in ("community/help.py", "payments/hub.py"):
        yield BASE / name, (BASE / name).read_text(encoding="utf-8")


def test_autopay_has_one_spelling():
    wrong = [str(p) for p, text in shown_texts() if re.search(r"auto-pay", text, re.I)]
    assert not wrong


def test_the_manual_calls_the_setup_guide_by_its_name():
    wrong = [
        p.name
        for p in (BASE / "docs/manual").glob("*.md")
        if "setup wizard" in p.read_text(encoding="utf-8").lower()
    ]
    assert not wrong


@pytest.mark.parametrize(
    ("page", "button", "panel"),
    [("documents", "to-new-folder", "new-folder"), ("announcements", "to-publish", "publish")],
)
def test_the_button_is_at_the_top_and_opens_its_form(client, page, button, panel):
    client.force_login(make_member(board=True))
    html = client.get(reverse(page)).content.decode()
    assert f'data-opens="{panel}"' in html and f'id="{panel}"' in html
    assert html.index(f'data-testid="{button}"') < html.index(f'id="{panel}"')
    client.force_login(make_member(lots=[LotFactory()]))
    assert f'data-testid="{button}"' not in client.get(reverse(page)).content.decode()


def invoice(by):
    return operations.create_invoice(
        vendor=Vendor.objects.create(name="Pretend Lawns LLC (test)"),
        number="T-1",
        invoice_date=timezone.localdate(),
        amount_cents=180_00,
        category=ExpenseCategory.objects.create(code="5200", name="Landscaping"),
        actor=by,
    )


def test_a_draft_invoice_has_its_one_next_step_under_next(client):
    manager = make_member(roles=[Role.MANAGER])
    inv = invoice(manager)
    client.force_login(manager)
    html = client.get(reverse("invoice_detail", args=[inv.pk])).content.decode()
    assert html.count('data-testid="wf-step-submit"') == 1
    assert html.index('data-testid="wf-step-submit"') < html.index('id="invoice-file"')


def test_a_meeting_too_soon_for_its_notice_names_the_first_day_that_works(client):
    board = make_member(board=True)
    meeting = governance.create_meeting(
        title="Annual meeting",
        kind="annual",
        location="Library room",
        starts_at=timezone.now() + datetime.timedelta(days=3),
        agenda="",
        actor=board,
    )
    days, _citation = governance.required_notice(meeting)
    first = timezone.localdate() + datetime.timedelta(days=days)
    assert governance.notice_fits_on(meeting) == first
    client.force_login(board)
    html = client.get(reverse("meeting_detail", args=[meeting.pk])).content.decode()
    assert f"still leaves enough time is {first:%B} {first.day}, {first.year}" in html


def test_an_account_of_a_called_off_sale_never_reads_active():
    day = timezone.localdate() + datetime.timedelta(days=9)
    row = Account(opened_on=day, closed_on=day)
    assert row.status_label == "Active"
    row.called_off_at = timezone.now()
    assert row.status_label == "Sale called off"


def test_the_chosen_filters_number_can_be_read_in_dark_mode():
    css = (BASE / "static/css/site.css").read_text(encoding="utf-8")
    [rule] = re.findall(r'\.filters a\[aria-current="true"\] > \.badge \{[^}]*\}', css)
    assert "var(--surface)" in rule and "color: var(--ink)" in rule


@pytest.mark.parametrize("dead", [True, False])
def test_a_home_whose_only_login_cannot_be_emailed_gets_the_voting_letter(dead):
    """#830, C2: the ballot email went to an address known not to accept mail, the home
    counted as reached and got no letter."""
    from comms import bounces
    from comms.models import EmailBounce
    from core import features
    from core.policy import SYSTEM
    from core.scoping import system_access
    from governance import paper_voting

    features.set_feature(bounces.FEATURE, True, actor=SYSTEM)
    lot = LotFactory(street_address="16 Fernhill Way")
    owner = make_member(lots=[lot], email="dead.address@example.com")
    now = timezone.now()
    with system_access("test"):
        if dead:
            EmailBounce.objects.create(
                person=owner.person,
                address_hash=bounces.address_hash("dead.address@example.com"),
                kind="hard",
                mail_kind="notice",
                status="5.1.1",
                sent_at=now,
                received_at=now,
                dedupe="one",
            )
    assert (lot.pk in paper_voting.unreached_lot_ids()) is dead
    make_member(lots=[lot], email="co.owner@example.com")  # a co-owner's login still reaches it
    assert lot.pk not in paper_voting.unreached_lot_ids()
