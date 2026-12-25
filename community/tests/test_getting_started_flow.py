"""Getting started one step per screen (owner, 2026-11-30): shown once after
the first sign-in, resumable from Help and the dashboard card, steps by role
and derived from what is recorded, skipped steps staying on the card, a
step's page returning to the flow (a ``?next=`` only to the flow itself),
Help as the one guidance entry, plain HTML with big buttons. Fictional data
only."""

from __future__ import annotations

import datetime
import html
from pathlib import Path
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from community import checklist
from community.models import ContactProfile, HelpMark, Role
from community.tests import test_owner_help as base
from community.tests.factories import make_member

pytestmark = pytest.mark.django_db

w = base.w
FLOW = "/help/getting-started/steps/"


def _step_url(key):
    return reverse("getting_started_step", args=[key])


def _keys(user):
    return [s.key for s in checklist.steps(user)]


# --- Once after the first sign-in, then resumable ----------------------------------------------


def test_the_first_sign_in_opens_the_flow_once(client, w):
    client.force_login(w["tenant"])
    response = client.post(reverse("account_setup_done"))
    assert response["Location"] == reverse("getting_started_flow") == FLOW
    first = client.get(FLOW)
    assert first.status_code == 302 and first["Location"] == _step_url("signin")
    page = client.get(first["Location"]).content.decode()
    assert "Step 1 of" in page and 'data-testid="flow-step-signin"' in page
    # Seen once: the next end of setup goes to the dashboard.
    assert client.post(reverse("account_setup_done"))["Location"] == reverse("home")
    assert HelpMark.objects.filter(user=w["tenant"], kind=HelpMark.Kind.WELCOME).count() == 1


def test_resumable_from_help_and_the_dashboard_card(client, w):
    client.force_login(w["owner"])
    help_page = client.get(reverse("help")).content.decode()
    assert 'data-testid="help-tile-getting-started"' in help_page
    assert f'href="{FLOW}"' in help_page
    home = client.get(reverse("home")).content.decode()
    found = checklist.for_user(w["owner"])
    # Owner 2026-12-21: one "Finish setting up · N of M done" item opening the list, with
    # Not now (30 days) and Don't show again.
    _count, line = checklist.summary(found)
    assert 'data-testid="checklist-links"' in home
    assert (
        f"Finish setting up · {found.done} of {found.total} done" in home
        and html.escape(line) in home
    )
    assert 'data-testid="checklist-snooze"' in home and "Don't show again" in home
    assert f'href="{reverse("getting_started")}"' in home
    # Not now: gone for 30 days, back after.
    client.post(reverse("getting_started"), {"action": "snooze"})
    assert 'data-testid="checklist-links"' not in client.get(reverse("home")).content.decode()
    today = timezone.localdate()
    assert checklist.snoozed(w["owner"], today + datetime.timedelta(days=29))
    assert not checklist.snoozed(w["owner"], today + datetime.timedelta(days=30))
    # Don't show again: off the dashboard; the flow still opens from Help.
    client.post(reverse("getting_started"), {"action": "hide_all"})
    assert 'data-testid="checklist-links"' not in client.get(reverse("home")).content.decode()
    assert client.get(FLOW).status_code == 302


def test_skipped_steps_stay_waiting_on_the_card(client, w):
    client.force_login(w["owner"])
    page = client.get(_step_url("signin")).content.decode()
    assert f'href="{_step_url("contact")}"' in page  # Skip for now: a plain link
    client.get(_step_url("contact"))  # skipped signin
    signin = next(s for s in checklist.steps(w["owner"]) if s.key == "signin")
    assert not signin.done
    home = client.get(reverse("home")).content.decode()
    # This owner already has one method, so the step is a backup (SIR-1104) and optional:
    # it isn't among what the card counts and names (#431 BUG-004).
    assert signin.optional and signin.title.startswith("Add a backup")
    assert "Finish setting up" in home and "a backup sign-in" not in home
    # The flow starts again at the first step still waiting.
    assert client.get(FLOW)["Location"] == _step_url("signin")


def test_the_end_screen_lists_what_was_skipped(client, w):
    client.force_login(w["owner"])
    page = client.get(FLOW + "?end=1").content.decode()
    assert 'data-testid="flow-end"' in page and "You skipped" in page
    assert f'href="{_step_url("signin")}"' in page


# --- Derived state and Continue -------------------------------------------------------------


def test_done_steps_come_from_real_state_and_are_passed(client, w):
    from allauth.mfa.models import Authenticator

    owner = w["owner"]
    Authenticator.objects.create(user=owner, type=Authenticator.Type.WEBAUTHN, data={})
    client.force_login(owner)
    assert client.get(FLOW)["Location"] == _step_url("contact")
    page = client.get(_step_url("signin")).content.decode()
    assert 'data-testid="flow-step-done"' in page
    # Continue on a done step marks nothing and moves to the next waiting one.
    response = client.post(_step_url("signin"), {"action": "continue"})
    assert response["Location"] == _step_url("contact")
    assert not HelpMark.objects.filter(user=owner, kind=HelpMark.Kind.CONFIRMED).exists()


def test_continue_applies_the_step_s_own_button_for_this_login_only(client, w):
    owner, other = w["owner"], w["authorized"]
    client.force_login(owner)
    response = client.post(_step_url("contact"), {"action": "continue"})
    assert response.status_code == 302 and response["Location"].startswith(FLOW)
    assert next(s for s in checklist.steps(owner) if s.key == "contact").done
    assert not next(s for s in checklist.steps(other) if s.key == "contact").done
    client.post(_step_url("home"), {"action": "continue"})
    assert next(s for s in checklist.steps(owner) if s.key == "home").done


def test_an_unknown_step_is_not_found(client, w):
    client.force_login(w["owner"])
    assert client.get(_step_url("nope")).status_code == 404
    assert client.get(reverse("getting_started_go", args=["nope"])).status_code == 404


# --- Steps by role -------------------------------------------------------------------------------


def test_steps_by_role(client, w):
    owner = _keys(w["owner"])
    assert owner[:4] == ["signin", "contact", "notices", "home"]
    assert "tour" not in owner and "board_role" not in owner
    board = _keys(w["board"])  # a board member who owns a home
    assert {"board_role", "board_items", "board_decisions"} <= set(board)
    tenant = _keys(w["tenant"])
    assert "notifications" in tenant and "home" not in tenant and "statements" not in tenant
    # Staff without a home: no flow (Getting started shows their first-month list instead).
    client.force_login(w["board2"])
    assert client.get(FLOW).status_code == 404


def test_a_sysadmin_gets_the_sysadmin_setup_checklist(client, w):
    sysadmin = make_member(roles=[Role.SYSADMIN])
    keys = _keys(sysadmin)
    assert keys == ["signin", "sys_status", "sys_keys", "sys_tasks"]
    client.force_login(sysadmin)
    assert client.get(FLOW)["Location"] == _step_url("signin")
    response = client.get(reverse("getting_started_go", args=["sys_status"]))
    assert response["Location"].startswith(reverse("sysadmin_home"))
    assert next(s for s in checklist.steps(sysadmin) if s.key == "sys_status").done


def test_the_payments_step_shows_what_is_owed_and_the_three_options(client, w):
    with mock.patch("payments.autopay.autopay_enabled", return_value=True):
        client.force_login(w["owner"])
        page = client.get(_step_url("autopay")).content.decode()
    assert 'data-testid="flow-payments"' in page
    assert "Make a payment" in page and "Monthly auto-pay" in page and "Annual auto-pay" in page
    # Through the flow (owner report 2026-12-03), so the way back shows there.
    lot = w["lot"].pk
    for option in ("pay", "monthly", "annual"):
        assert f'href="{reverse("getting_started_go", args=["autopay"])}?to={option}-{lot}"' in page
    assert "option=pay&amp;home=" not in page
    assert "2 Bravo Way" not in page  # only this person's own homes


def test_the_payments_step_owes_only_today_s_owners_account_after_a_sale(client, w):
    """BUG-004 (0.54.0): the seller's unpaid balance is never the buyer's
    "You owe", and the seller's credit never nets it off."""
    from community import services as community
    from community.tests.factories import days_ago
    from core.policy import SYSTEM
    from ledger import services as ledger
    from ledger.models import EntryKind

    ledger.post_charge(
        lot=w["lot"],
        kind=EntryKind.RESALE_FEE,
        amount_cents=120_000,
        description="Unpaid before the sale (test)",
        posted_on=days_ago(30),
        actor=SYSTEM,
    )
    buyer = make_member()
    # Sold today (the fixture's account contacts started today).
    community.transfer_lot(w["lot"], new_owners=[buyer.person], actor=w["board2"])
    with mock.patch("payments.autopay.autopay_enabled", return_value=True):
        client.force_login(buyer)
        page = client.get(_step_url("autopay"))
    rows = page.context["payments"]
    assert [r["lot"].pk for r in rows] == [w["lot"].pk]
    assert rows[0]["owed"] == 0
    assert "1,200.00" not in page.content.decode()
    # The whole home still shows it to the board (the seller's account).
    assert ledger.balance(w["lot"].pk) == 120_000


# --- Going to a step's page and coming back ------------------------------------------------------


def test_a_saved_page_returns_to_the_flow(client, w):
    client.force_login(w["owner"])
    response = client.get(reverse("getting_started_go", args=["contact"]))
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("my_profile") + "?next=")
    assert response["Location"].endswith("#contact")
    # Other pages show the way back while the step is remembered.
    page = client.get(reverse("mfa_index")).content.decode()
    assert 'data-testid="flow-return"' in page and _step_url("contact") in page
    with mock.patch("community.tasks.notify_board.defer"):
        saved = client.post(
            reverse("my_profile"), {"section": "mailing", "where": "home", "state": "PA"}
        )
    assert saved.status_code == 302 and saved["Location"] == _step_url("contact")
    # Used once: the bar is gone.
    assert 'data-testid="flow-return"' not in client.get(reverse("help")).content.decode()


@pytest.mark.parametrize(
    "nxt",
    [
        "https://evil.example/",
        "//evil.example/help/getting-started/steps/",
        "/admin/",
        "/accounts/logout/",
        "https:/evil.example" + FLOW,
        "/\\evil.example" + FLOW,
        "javascript:alert(1)",
    ],
)
def test_next_never_leaves_the_flow(client, w, nxt):
    client.force_login(w["owner"])
    with mock.patch("community.tasks.notify_board.defer"):
        response = client.post(
            reverse("my_profile"),
            {"section": "mailing", "where": "home", "state": "PA", "next": nxt},
        )
    assert response.status_code == 302
    assert response["Location"] == reverse("my_profile") + "#mailing"


def test_next_to_a_flow_step_is_followed(client, w):
    client.force_login(w["owner"])
    with mock.patch("community.tasks.notify_board.defer"):
        response = client.post(
            reverse("my_profile") + "?next=" + _step_url("contact"),
            {"section": "mailing", "where": "home", "state": "PA"},
        )
    assert response["Location"] == _step_url("contact")


# --- Every link on a step screen goes through the flow (owner report 2026-12-03) ----------------


def _autopay_page(client, user):
    with mock.patch("payments.autopay.autopay_enabled", return_value=True):
        client.force_login(user)
        return client.get(_step_url("autopay")).content.decode()


@pytest.mark.parametrize("option", ["pay", "monthly", "annual"])
def test_a_payment_option_opens_with_the_way_back(client, w, option):
    from payments import hub

    _autopay_page(client, w["owner"])
    lot = w["lot"].pk
    with mock.patch("payments.autopay.autopay_enabled", return_value=True):
        response = client.get(
            reverse("getting_started_go", args=["autopay"]) + f"?to={option}-{lot}"
        )
    assert response.status_code == 302
    url = hub.option_url(lot, getattr(hub, option.upper()))
    base, _, fragment = url.partition("#")
    assert response["Location"].startswith(base + "&next=")
    assert response["Location"].endswith("#" + fragment)
    assert client.session[checklist.FLOW_SESSION] == _step_url("autopay")
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="flow-return"' in page and _step_url("autopay") in page


@pytest.mark.parametrize(
    "choice",
    ["https://evil.example/", "/admin/", "documents?x=1", "pay-x", "monthly-", "", "my_account "],
    ids=["absolute-url", "path", "query", "bad-home", "no-home", "empty", "trailing-space"],
)
def test_an_unknown_choice_is_not_found(client, w, choice):
    client.force_login(w["owner"])
    for key in ("autopay", "ask"):
        response = client.get(reverse("getting_started_go", args=[key]), {"to": choice})
        assert response.status_code == 404
    assert checklist.FLOW_SESSION not in client.session


def test_another_homes_payment_option_is_not_found(client, w):
    """Cross-owner: owner A cannot open owner B's home's option through the flow."""
    from community.models import Lot
    from core.scoping import system_access

    with system_access("test"):
        lot_b = Lot.objects.get(street_address="2 Bravo Way")
    client.force_login(w["owner"])
    with mock.patch("payments.autopay.autopay_enabled", return_value=True):
        for option in ("pay", "monthly", "annual"):
            response = client.get(
                reverse("getting_started_go", args=["autopay"]), {"to": f"{option}-{lot_b.pk}"}
            )
            assert response.status_code == 404
    # A tour tile is not a payment option either (choices are per step).
    assert (
        client.get(reverse("getting_started_go", args=["autopay"]), {"to": "documents"}).status_code
        == 404
    )


def test_every_link_on_every_step_screen_goes_through_the_flow(client, w):
    """Inside the step card, every link is the step's own go link or a flow
    page; the flow's own Back / Skip and the crumbs stay flow navigation."""
    import re

    go_prefix = reverse("getting_started_go", args=["x"]).rsplit("x", 1)[0]
    for who in ("owner", "board", "tenant", "authorized"):
        user = w[who]
        with mock.patch("payments.autopay.autopay_enabled", return_value=True):
            client.force_login(user)
            for key in _keys(user):
                page = client.get(_step_url(key)).content.decode()
                card = page.split(f'data-testid="flow-step-{key}"', 1)[1].split("</section>", 1)[0]
                for href in re.findall(r'<a [^>]*href="([^"]+)"', card):
                    assert href.startswith(go_prefix) or href.startswith(FLOW), (who, key, href)


# --- Help is the one guidance entry ----------------------------------------------------------


@pytest.mark.parametrize("who", ["owner", "authorized", "view_only", "tenant", "board"])
def test_help_is_the_only_guidance_entry_in_each_resident_menu(client, w, who):
    client.force_login(w[who])
    response = client.get(reverse("home"))
    labels = [i["label"] for s in response.context["nav"]["sections"] for i in s["items"]]
    assert "Help" in labels
    for gone in ("Frequently asked questions", "FAQ", "Welcome", "Getting started"):
        assert gone not in labels, gone
    assert "Who can do what" not in labels
    page = client.get(reverse("help")).content.decode()
    assert 'data-testid="help-tile-getting-started"' in page
    assert 'data-testid="help-tile-who"' in page
    # The pages and addresses stay; Help is current on them.
    for name in ("faq", "getting_started", "who_can_do_what"):
        response = client.get(reverse(name))
        assert response.status_code == 200, name
        current = [
            i["label"]
            for s in response.context["nav"]["sections"]
            for i in s["items"]
            if i["current"]
        ]
        assert current == ["Help"], name


def test_the_faq_tile_follows_its_feature_and_is_not_on_the_hub(client, w):
    from core import navigation
    from core.models import FeatureSetting

    assert "faq" not in [e[1] for rows in navigation.HUBS.values() for e in rows]
    client.force_login(w["owner"])
    assert 'data-testid="help-tile-faq"' in client.get(reverse("help")).content.decode()
    FeatureSetting.objects.create(key="faq", enabled=False)
    assert 'data-testid="help-tile-faq"' not in client.get(reverse("help")).content.decode()


def test_pages_search_finds_the_help_tiles(w):
    from core.page_search import pages

    titles = {r.title for r in pages(w["owner"], "getting started")}
    assert "Getting started" in titles
    assert "Frequently asked questions" in {r.title for r in pages(w["owner"], "faq")}
    assert "Budget and money" in {r.title for r in pages(w["owner"], "reserves")}


# --- Plain HTML, big buttons ---------------------------------------------------------------------


def test_the_flow_works_without_scripts_and_has_big_buttons(client, w):
    client.force_login(w["owner"])
    page = client.get(_step_url("contact")).content.decode()
    main = page.split("<main", 1)[1].split("</main>", 1)[0]
    assert "<script" not in main
    assert 'data-testid="flow-back"' in main and 'data-testid="flow-skip"' in main
    assert '<form method="post" action="' + _step_url("contact") + '"' in main
    assert "Step 2 of" in main
    css = Path("static/css/site.css").read_text()
    assert ".flow-nav .btn, .flow-nav button, .flow-actions .btn { min-height: 48px;" in css
    block = css.split("/* Getting started, one step per screen", 1)[1]
    assert "@media (max-width: 480px)" in block and "width: 100%" in block


def test_anonymous_visitors_are_sent_to_sign_in(client, w):
    for url in (FLOW, _step_url("signin"), reverse("getting_started_go", args=["signin"])):
        assert client.get(url)["Location"].startswith(reverse("account_login"))


def test_the_urgent_texts_step_is_done_only_by_urgent_texts(w):
    """#481: dues reminders by text are not the urgent notices the step offers."""
    from core.models import FeatureSetting
    from core.scoping import system_access

    owner = w["owner"]
    FeatureSetting.objects.create(key="sms", enabled=True)

    def done():
        return next(s for s in checklist.steps(owner) if s.key == "texts").done

    with system_access("t"):
        profile, _ = ContactProfile.objects.get_or_create(person=owner.person)
    profile.sms_number, profile.sms_verified_at = "+12155550123", timezone.now()
    profile.sms_dues = True
    profile.save()
    assert not done()
    profile.sms_opt_in = True
    profile.save()
    assert done()
