"""Decisions waiting for you (D134): one page for every decision waiting on a
board member, grouped by kind, with one confirmation for the batch kinds,
sign-in resets on their own button, recused items shown but not
actionable, every decision recorded and audited through its own service,
and the same count everywhere (page, dashboard, My items, side_stats)."""

from __future__ import annotations

import pytest
from django.urls import reverse

from accounts import mfa_reset
from accounts.models import VerificationMethod
from audit.models import AuditEvent
from community import services as community
from community.models import BoardSeatNomination, Person, Role, SysadminNomination
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core import batch_decisions, decisions, delayed, my_items, security_level
from core.scoping import system_access
from core.tests.test_security_level import fresh
from governance.tests.test_board_agenda import _fresh

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path (the rows pinned below); the
    owner's starting values (D181 addendum) are tested in
    core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch)


@pytest.fixture
def w(settings):
    settings.BOARD_SEAT_SECOND_APPROVAL = True
    b1 = make_member(board=True)
    b2 = make_member(board=True)
    b3 = make_member(board=True, lots=[LotFactory(street_address="3 Charlie Way")])
    owner = make_member(lots=[LotFactory(street_address="9 Owner Way")])
    data = {
        "b1": b1,
        "b2": b2,
        "b3": b3,
        "owner": owner,
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "sysadmin": make_member(roles=[Role.SYSADMIN]),
    }
    _, data["seat"] = community.propose_board_seat(
        person=PersonFactory(), seat_type="owner_elected", term_start=days_ago(1), actor=b1
    )
    with system_access("t"):
        b3_person = Person.objects.get(user=b3)
    # b3's own nomination: b3 is recused from it.
    data["nomination"] = community.nominate_sysadmin(person=b3_person, actor=b1)
    data["reset"] = mfa_reset.start_reset(
        subject=owner, actor=b1, verification_method=VerificationMethod.IN_PERSON
    )
    # b3's own sign-in reset: recused for b3.
    data["own_reset"] = mfa_reset.start_reset(
        subject=b3, actor=b1, verification_method=VerificationMethod.IN_PERSON
    )
    _, data["lowering"] = security_level.change(level="low", actor=b1, request=fresh(b1))
    return data


def _kinds(user):
    return {(r["kind"], r["target_id"]) for r in decisions.waiting(user)}


def test_every_kind_waits_on_the_other_board_members_not_the_proposer(w):
    b2 = _kinds(w["b2"])
    assert ("seat_nomination", w["seat"].pk) in b2
    assert ("sysadmin_nomination", w["nomination"].pk) in b2
    assert ("mfa_reset", w["reset"].pk) in b2
    assert ("mfa_reset", w["own_reset"].pk) in b2
    assert ("delayed_agree_sensitive", w["lowering"].pk) in b2
    # b1 proposed all of them: nothing waits on b1.
    assert not {k for k, _ in _kinds(w["b1"])} & {
        "seat_nomination",
        "sysadmin_nomination",
        "mfa_reset",
        "delayed_agree_sensitive",
    }


def test_recused_items_show_as_recused_and_are_not_counted(client, w):
    b3 = _kinds(w["b3"])
    assert ("sysadmin_nomination", w["nomination"].pk) not in b3
    assert ("mfa_reset", w["own_reset"].pk) not in b3
    recused = {(r["kind"], r["target_id"]) for r in decisions.recused(w["b3"])}
    assert ("sysadmin_nomination", w["nomination"].pk) in recused
    assert ("mfa_reset", w["own_reset"].pk) in recused
    client.force_login(w["b3"])
    page = client.get(reverse("decisions")).content.decode()
    assert 'data-testid="decisions-recused"' in page and "Recused" in page
    assert f"choice_sysadmin_nomination_{w['nomination'].pk}" not in page
    assert reverse("reset_decide", args=[w["own_reset"].pk, "approve"]) not in page
    # And the batch refuses it like the service does.
    out = batch_decisions.record_all(
        [batch_decisions.Decision("sysadmin_nomination", w["nomination"].pk, "approve")],
        fresh=True,
        actor=w["b3"],
        sensitive_fresh=True,
    )
    assert not out[0].ok and "about you" in out[0].message


def test_the_count_is_the_same_list_everywhere(client, w):
    b2 = w["b2"]
    items = my_items.items_for(b2)
    tagged = [i for i in items if i.decision]
    assert decisions.count(b2) == len(tagged) == batch_decisions.waiting_count(b2)
    assert decisions.count(b2) >= 5
    client.force_login(b2)
    response = client.get(reverse("home"))
    page = response.content.decode()
    assert f"Decisions waiting for you ({decisions.count(b2)})" in page
    assert reverse("decisions") in page
    # side_stats reads the same My items list: every decision is a board item.
    stats = my_items.side_stats(response.wsgi_request)
    assert stats[my_items.BOARD_SIDE]["n"] >= decisions.count(b2)
    assert sum(1 for i in my_items.items_for_request(response.wsgi_request) if i.decision) == (
        decisions.count(b2)
    )
    page = client.get(reverse("decisions")).content.decode()
    for row in decisions.waiting(b2):
        assert row["title"] in page


def test_one_confirmation_records_each_through_its_own_service(client, w):
    url = reverse("decisions")
    client.force_login(w["b2"])
    choices = {
        f"choice_seat_nomination_{w['seat'].pk}": "approve",
        f"choice_sysadmin_nomination_{w['nomination'].pk}": "object",
        f"choice_delayed_agree_sensitive_{w['lowering'].pk}": "approve",
    }
    response = client.post(url, {"action": "review", **choices})
    assert response.status_code == 302
    review = client.get(response["Location"]).content.decode()
    assert "You are approving 2 and objecting to 1." in review
    response = client.post(
        url, {"action": "confirm", "reviewed_list": client.session["decisions_batch"]["id"]}
    )
    assert "reauthenticate" in response["Location"]  # not fresh: nothing recorded
    with system_access("t"):
        assert BoardSeatNomination.objects.get(pk=w["seat"].pk).outcome == ""
    _fresh(client)
    client.post(
        url, {"action": "confirm", "reviewed_list": client.session["decisions_batch"]["id"]}
    )
    with system_access("t"):
        assert BoardSeatNomination.objects.get(pk=w["seat"].pk).outcome == "approved"
        assert SysadminNomination.objects.get(pk=w["nomination"].pk).outcome == "declined"
    assert delayed.state(w["lowering"]).state == delayed.WAITING
    for action in (
        "seat.proposal_decided",
        "role.sysadmin_declined",
        "delayed.agreed",
        "decisions.batch_submitted",
    ):
        assert AuditEvent.objects.filter(action=action).exists(), action
    batch = AuditEvent.objects.get(action="decisions.batch_submitted")
    assert batch.metadata["recorded"] == 3


def _outcome(nomination):
    with system_access("t"):
        return type(nomination).objects.get(pk=nomination.pk).outcome


@pytest.mark.parametrize("sent", ["the first list's", "none"])
def test_one_confirmation_is_for_the_list_it_was_pressed_on(client, w, sent):
    """#537: a list confirmed without a recent check was sent again after it, and
    recorded whatever another tab had put in its place meanwhile."""
    from core import fresh_resume

    url = reverse("decisions")
    client.force_login(w["b2"])
    first = {f"choice_sysadmin_nomination_{w['nomination'].pk}": "approve"}
    review = client.post(url, {"action": "review", **first})["Location"]
    page = client.get(review).content.decode()
    press = {"action": "confirm", "reviewed_list": client.session["decisions_batch"]["id"]}
    assert f'name="reviewed_list" value="{press["reviewed_list"]}"' in page
    assert "reauthenticate" in client.post(url, press)["Location"]
    record = client.session[fresh_resume.SESSION_KEY]
    # The press is kept whole across the check, and the page lists no odd word.
    assert dict(record["fields"]) == {k: [v] for k, v in press.items()}
    assert not record["stripped"] and fresh_resume.labels(record) == ([], 0)
    # Another tab: a different list, reviewed and not confirmed.
    client.post(url, {"action": "review", f"choice_seat_nomination_{w['seat'].pk}": "approve"})
    _fresh(client)
    if sent == "none":
        press.pop("reviewed_list")
    response = client.post(url, press, follow=True)
    text = response.content.decode()
    assert "Nothing was recorded" in text and "Check your decisions" in text
    assert _outcome(w["seat"]) == "" and _outcome(w["nomination"]) == ""
    assert not AuditEvent.objects.filter(action="decisions.batch_submitted").exists()
    # Its own press records it.
    now = client.session["decisions_batch"]["id"]
    client.post(url, {"action": "confirm", "reviewed_list": now})
    assert _outcome(w["seat"]) == "approved" and _outcome(w["nomination"]) == ""


def test_a_batch_that_recorded_nothing_asks_for_the_check_it_names(client, w, monkeypatch):
    """The choices stay, so they are sent again after the check."""
    from types import SimpleNamespace

    from core import batch_decisions, fresh_resume

    words = "Another board member decides. Confirm it's you first, then try again."

    def refused(chosen, *, request, **kwargs):
        fresh_resume.offer(words, request=request)
        return [SimpleNamespace(ok=False, message=words, decision=d) for d in chosen]

    url = reverse("decisions")
    client.force_login(w["b2"])
    client.post(url, {"action": "review", f"choice_seat_nomination_{w['seat'].pk}": "approve"})
    monkeypatch.setattr(batch_decisions, "needs_sensitive", lambda chosen: False)
    monkeypatch.setattr(batch_decisions, "record_all", refused)
    response = client.post(
        url, {"action": "confirm", "reviewed_list": client.session["decisions_batch"]["id"]}
    )
    assert "reauthenticate" in response["Location"]
    assert client.session["decisions_batch"] and client.session[fresh_resume.SESSION_KEY]


def test_a_sensitive_kind_needs_a_fresh_check_on_the_one_clock(w):
    chosen = [
        batch_decisions.Decision("sysadmin_nomination", w["nomination"].pk, "approve"),
        batch_decisions.Decision("seat_nomination", w["seat"].pk, "approve"),
    ]
    # 20 minutes old: past the Medium window (15).
    out = batch_decisions.record_all(chosen, actor=w["b2"], request=fresh(w["b2"], age=1200))
    assert [o.ok for o in out] == [False, False]
    assert "passkey or authenticator" in out[0].message
    with system_access("t"):
        assert SysadminNomination.objects.get(pk=w["nomination"].pk).is_open
    # 10 minutes old: within it, for sysadmin too (no 5-minute cap, D168).
    out = batch_decisions.record_all(chosen, actor=w["b2"], request=fresh(w["b2"], age=600))
    assert [o.ok for o in out] == [True, True]


def test_sign_in_resets_never_go_into_a_batch(client, w):
    with pytest.raises(batch_decisions.BatchError, match="own button"):
        batch_decisions.clean([batch_decisions.Decision("mfa_reset", w["reset"].pk, "approve")])
    client.force_login(w["b2"])
    page = client.get(reverse("decisions")).content.decode()
    approve = reverse("reset_decide", args=[w["reset"].pk, "approve"])
    assert approve in page and "and show code" in page
    assert f"choice_mfa_reset_{w['reset'].pk}" not in page
    assert w["owner"].email in page  # whose authenticators go
    response = client.post(approve)
    assert "reauthenticate" in response["Location"]  # D168: a reset asks
    _fresh(client)
    response = client.post(approve)
    assert response.status_code == 200 and response.context["code"]
    assert AuditEvent.objects.filter(action="mfa_reset.approved").exists()


@pytest.mark.parametrize("who", ["owner", "manager", "auditor", "sysadmin"])
def test_only_the_board_opens_it(client, w, who):
    client.force_login(w[who])
    assert client.get(reverse("decisions")).status_code == 403
    assert decisions.waiting(w[who]) == [] and decisions.count(w[who]) == 0


def test_the_manager_records_nothing_through_it(w):
    out = batch_decisions.record_all(
        [batch_decisions.Decision("seat_nomination", w["seat"].pk, "approve")],
        fresh=True,
        actor=w["manager"],
        sensitive_fresh=True,
    )
    assert not out[0].ok


def test_old_pages_open_it_filtered(client, w):
    client.force_login(w["b2"])
    assert client.get(reverse("approvals"))["Location"] == reverse("decisions") + "?kind=second"
    assert client.get(reverse("agenda_decisions"))["Location"] == reverse("decisions")
    page = client.get(reverse("decisions") + "?kind=second").content.decode()
    assert 'data-testid="decisions-filter"' in page and "Second approvals" in page
    assert f"choice_seat_nomination_{w['seat'].pk}" in page
    assert f"choice_delayed_agree_sensitive_{w['lowering'].pk}" not in page
    # The proposer keeps Withdraw / Cancel for what waits on someone else.
    client.force_login(w["b1"])
    page = client.get(reverse("decisions") + "?kind=second").content.decode()
    assert reverse("seat_nomination_decide", args=[w["seat"].pk, "decline"]) in page
    assert reverse("reset_decide", args=[w["reset"].pk, "cancel"]) in page
    # The old links on My items lead to the new page.
    urls = {i.url for i in my_items.items_for(w["b2"]) if i.area == "Second approvals"}
    assert urls == {reverse("decisions") + "?kind=second"}


def test_dashboard_this_week_my_items_and_the_switch_read_the_decisions_list(client, w):
    """Integration 0.49.0: the dashboard's "Decisions waiting for you" and
    This week (D133), My items, the Homeowner/Board switch (D116) and the
    Decisions page (D134) all count from the one My items list."""
    b3 = w["b3"]  # board member with a home (so the switch shows) and recused items
    client.force_login(b3)
    response = client.get(reverse("home"))
    page = response.content.decode()
    dash, nav = response.context["dash"], response.context["nav"]
    stats = my_items.side_stats(response.wsgi_request)
    waiting = decisions.count(b3)
    assert waiting >= 3  # seat proposal, the owner's reset, the level lowering
    # Dashboard and This week: the same count, the same page.
    assert dash["decisions"] == waiting
    assert f"Decisions waiting for you ({waiting})" in page
    assert dash["week"].total == stats[my_items.BOARD_SIDE]["n"] >= waiting
    assert dash["week"].start_url in (reverse("decisions"), dash["week"].rows[0].item.url)
    assert reverse("agenda_decisions") not in page  # straight to the page, no redirect
    # The switch's two segments are side_stats, and they add up to My items.
    mode = nav["mode_info"]
    assert mode["board_count"] == stats[my_items.BOARD_SIDE]["n"]
    assert mode["home_count"] == stats[my_items.HOME]["n"]
    every = my_items.items_for_request(response.wsgi_request)
    assert len(every) == mode["board_count"] + mode["home_count"]
    # The menu's My items badge counts the current mode's side (b067), the
    # same number as that segment of the switch.
    total = my_items.nav_counts(b3, response.wsgi_request)["my_items"]
    assert total == mode[f"{mode['current']}_count"]
    # The Decisions page itself: the same number, recused items not counted.
    response = client.get(reverse("decisions"))
    assert response.context["total"] == waiting
    assert waiting == sum(1 for i in my_items.items_for(b3) if i.decision)


def test_rows_show_the_choice_inline_and_submit_stays_in_view(client, w):
    """WD-BOARD-008 (0.68.0): each row shows its facts and the choice without
    opening it; Submit is in a bar that stays on screen and says nothing is
    saved until it is pressed."""
    client.force_login(w["b2"])
    page = client.get(reverse("decisions")).content.decode()
    row = page.split('data-testid="batch-other"')[1].split("</section>")[0]
    assert 'type="radio"' in row and "<details" not in row
    assert 'data-testid="decision-facts"' in row
    bar = page.split('data-testid="decisions-submit-bar"')[1]
    assert "Submit my decisions" in bar and "Nothing is saved until you press Submit" in bar
    assert 'data-testid="decisions-intro"' in page


def test_invoice_rows_carry_amount_and_who_entered_it(w):
    from operations.models import ExpenseCategory, Invoice, Vendor

    inv = Invoice.objects.create(
        vendor=Vendor.objects.create(name="Pond Co (test)"),
        number="P-1",
        invoice_date=days_ago(3),
        due_date=days_ago(-10),
        amount_cents=18000,
        category=ExpenseCategory.objects.create(code="5300", name="Pond"),
        entered_by=w["manager"],
        state="pending_approval",
    )
    (item,) = [i for i in my_items.items_for(w["b2"]) if i.url.endswith(f"/{inv.pk}/")]
    assert "$180.00" in item.detail
    assert "entered by" in item.detail
    assert item.due == inv.due_date
