"""Community vendor reviews (D140): who writes and reads, the board's decision
before anything shows, edits, withdraw, report and hide, merging duplicates,
the feature switch, the disclaimer and the phone layout."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services
from community import vendor_reviews as svc
from community.models import (
    Account,
    CommunityVendor,
    Person,
    ReviewDecision,
    ReviewRevision,
    Role,
    VendorMerge,
    VendorReview,
    VendorTrade,
)
from community.tests.factories import LotFactory, UserFactory, enroll_totp, make_member
from core import features, policy
from core.append_only import AppendOnlyError
from core.models import FeatureSetting
from core.policy import SYSTEM
from core.scoping import UnscopedQueryError, system_access

pytestmark = pytest.mark.django_db

TODAY = timezone.localdate()  # the clock stays on this day (conftest)
WORK = {
    "rating": 5,
    "work_kind": "Replaced a water heater",
    "worked_on": TODAY.replace(day=1),
    "cost_band": "500_2000",
    "text": "They came on time, explained everything and cleaned up afterwards.",
    "hire_again": True,
}


def _contact(lot, kind):
    with system_access("test"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    user = UserFactory()
    person = services.record_person(display_name=f"{kind} person", actor=SYSTEM)
    with system_access("test"):
        Person.objects.filter(pk=person.pk).update(user=user)
    enroll_totp(user)
    services.add_account_contact(account, person=person, kind=kind, actor=SYSTEM)
    return user


@pytest.fixture
def w():
    FeatureSetting.objects.create(key="vendor_reviews", enabled=True)
    svc.ensure_default_trades()  # a flushed test database loses the migration's rows
    lot_a, lot_b, lot_board = LotFactory(), LotFactory(), LotFactory()
    plumbing = VendorTrade.objects.get(name="Plumbing")
    return {
        "lot_a": lot_a,
        "lot_b": lot_b,
        "lot_board": lot_board,
        "owner_a": make_member(lots=[lot_a]),
        "owner_b": make_member(lots=[lot_b]),
        "board": make_member(board=True, lots=[lot_board]),
        "board2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "view_only": _contact(lot_a, "view_only"),
        "tenant": _contact(lot_b, "tenant"),
        "plumbing": plumbing,
    }


def _vendor(w, name="Acme Plumbing", user=None):
    return svc.create_vendor(
        actor=user or w["owner_a"], name=name, trade=w["plumbing"], website="acme.example"
    )


def _review(w, user=None, vendor=None, **over):
    user = user or w["owner_a"]
    lot = svc.writer_lots(user)[0]
    return svc.submit_review(
        actor=user,
        vendor=vendor,
        new_vendor=None if vendor else {"name": "Acme Plumbing", "trade": w["plumbing"]},
        lot=lot,
        **{**WORK, **over},
    )


def _approved(w, vendor=None, user=None, **over):
    review = _review(w, user=user, vendor=vendor, **over)
    svc.decide(actor=w["board2"], review=review, approve=True)
    review.refresh_from_db()
    return review


def _body(client, user, url):
    client.force_login(user)
    response = client.get(url)
    assert response.status_code == 200, url
    return response.content.decode()


# --- Who can do what ---


def test_owner_contact_and_tenant_write_view_only_does_not(w):
    for who in ("owner_a", "tenant"):
        assert policy.can(w[who], "vendor_review.write"), who
    assert not policy.can(w["view_only"], "vendor_review.write")
    assert policy.can(w["view_only"], "vendor_review.view")
    assert not policy.can(w["manager"], "vendor_review.write")
    with pytest.raises(Exception):  # noqa: B017 - PermissionDenied
        svc.submit_review(
            actor=w["view_only"],
            vendor=None,
            new_vendor={"name": "X Co", "trade": w["plumbing"]},
            lot=w["lot_a"],
            **WORK,
        )


def test_former_owner_has_no_vendor_review_pages(client, w):
    """Former owners keep a read-only login with no current community pages
    (docs/claude/authorization.md), so they neither read nor write."""
    former = make_member(lots=[LotFactory()])
    with system_access("test"):
        from community.models import Ownership

        own = Ownership.objects.get(person__user=former)
    services.end_ownership(own, actor=SYSTEM)
    assert not policy.can(former, "vendor_review.view")
    assert not policy.can(former, "vendor_review.write")
    client.force_login(former)
    assert client.get(reverse("vendor_reviews")).status_code == 403
    assert client.get(reverse("vendor_review_write")).status_code == 403


def test_view_only_contact_reads_but_the_write_page_is_refused(client, w):
    _approved(w)
    body = _body(client, w["view_only"], reverse("vendor_reviews"))
    assert "Acme Plumbing" in body
    assert "Write a review" not in body
    assert client.get(reverse("vendor_review_write")).status_code == 403


def test_anonymous_visitors_are_sent_to_sign_in(client, w):
    vendor = _approved(w).vendor
    for url in (
        reverse("vendor_reviews"),
        reverse("vendor_review_vendor", args=[vendor.pk]),
        reverse("vendor_review_write"),
        reverse("vendor_review_mine"),
        reverse("vendor_review_moderation"),
        reverse("vendor_review_merge"),
        reverse("vendor_review_suggest"),
    ):
        response = client.get(url)
        assert response.status_code == 302 and response["Location"].startswith(
            reverse("account_login")
        ), url


# --- Nothing is visible before approval ---


def test_nothing_shows_before_the_board_approves(client, w):
    review = _review(w)
    vendor = review.vendor
    # Not in the list, not on the vendor page, not in search, not in suggestions.
    for who in ("owner_b", "tenant", "view_only", "board2"):
        body = _body(client, w[who], reverse("vendor_reviews"))
        assert "Acme Plumbing" not in body, who
    client.force_login(w["owner_b"])
    assert client.get(reverse("vendor_review_vendor", args=[vendor.pk])).status_code == 404
    assert svc.suggestions(w["owner_b"], "acme") == []
    assert client.get(reverse("vendor_review_suggest"), {"q": "acme"}).json() == {"results": []}
    # The writer sees their own waiting review; so do the board and the manager.
    assert "waiting" in _body(client, w["owner_a"], reverse("vendor_review_mine")).lower()
    assert "Acme Plumbing" in _body(client, w["board2"], reverse("vendor_review_moderation"))
    assert "Acme Plumbing" in _body(client, w["manager"], reverse("vendor_review_moderation"))
    # The manager and the board see the waiting item but a resident does not.
    assert client.get(reverse("vendor_review_moderation")).status_code == 200  # manager
    client.force_login(w["owner_b"])
    assert client.get(reverse("vendor_review_moderation")).status_code == 403


def test_approved_review_shows_with_the_stats_to_everyone_signed_in(client, w):
    first = _approved(w)
    _approved(w, vendor=first.vendor, user=w["owner_b"], rating=3, hire_again=False)
    vendor = first.vendor
    body = _body(client, w["tenant"], reverse("vendor_review_vendor", args=[vendor.pk]))
    assert "4 of 5" in body  # average of 5 and 3
    assert "2 reviews" in _flat(body)
    assert "50% would hire again" in _flat(body)
    assert body.index("Replaced a water heater") > 0
    listing = _body(client, w["owner_b"], reverse("vendor_reviews"))
    assert "Acme Plumbing" in listing and "4 of 5" in listing


def test_the_writer_chooses_name_or_a_homeowner_and_the_board_always_sees_who(client, w):
    anon = _approved(w, show_identity=False)
    named = _approved(w, vendor=anon.vendor, user=w["owner_b"], show_identity=True)
    url = reverse("vendor_review_vendor", args=[anon.vendor.pk])
    resident = _body(client, w["tenant"], url)
    assert "A homeowner" in resident
    assert w["lot_b"].label in resident
    assert w["lot_a"].label not in resident
    board = _body(client, w["board2"], url)
    assert w["lot_a"].label in board and w["lot_b"].label in board
    assert named.pk != anon.pk


def test_review_text_is_escaped_with_line_breaks_only(client, w):
    nasty = "<script>alert(1)</script> and <b>bold</b> **x**\nsecond line, long enough"
    review = _approved(w, text=nasty)
    body = _body(client, w["owner_b"], reverse("vendor_review_vendor", args=[review.vendor.pk]))
    assert "<script>alert(1)</script>" not in body
    assert "&lt;script&gt;" in body
    assert "<b>bold</b>" not in body
    assert "<br>" in body  # the line break


# --- Moderation ---


def test_decline_needs_a_reason_and_the_writer_sees_it(
    client, w, django_capture_on_commit_callbacks
):
    review = _review(w)
    with pytest.raises(svc.ReviewError):
        svc.decide(actor=w["board2"], review=review, approve=False, reason="")
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        svc.decide(actor=w["board2"], review=review, approve=False, reason="Mentions a neighbor")
    review.refresh_from_db()
    assert review.state == "declined"
    assert any("declined" in m.subject.lower() for m in mail.outbox)
    body = _body(client, w["owner_a"], reverse("vendor_review_mine"))
    assert "Mentions a neighbor" in body
    # Still nothing public, and the decision cannot be changed or taken twice.
    assert not svc.directory(w["owner_b"]).exists()
    with pytest.raises(svc.ReviewError):
        svc.decide(actor=w["board2"], review=review, approve=True)
    decision = ReviewDecision.objects.unscoped("t").get(revision=review.latest_revision)
    with pytest.raises(AppendOnlyError):
        decision.reason = "changed"
        decision.save()


def test_approval_tells_the_writer(w, django_capture_on_commit_callbacks):
    review = _review(w)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        svc.decide(actor=w["board2"], review=review, approve=True)
    assert any("approved" in m.subject.lower() for m in mail.outbox)


def test_the_writer_email_subject_uses_the_short_name(w, django_capture_on_commit_callbacks):
    # Email subjects call the association by its short name (b-dashfix); the
    # sign-off keeps the site name.
    services.update_profile(
        legal_name="Fictional Farms Homeowners Association",
        fiscal_year_start_month=1,
        short_name="Oak Creek",
        actor=w["board"],
    )
    review = _review(w)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        svc.decide(actor=w["board2"], review=review, approve=True)
    sent = [m for m in mail.outbox if "approved" in m.subject.lower()]
    assert sent and all(m.subject.startswith("[Oak Creek] ") for m in sent)


def test_a_board_member_cannot_moderate_their_own_review(client, w):
    own = _review(w, user=w["board"], vendor=None)
    with pytest.raises(Exception) as err:
        svc.decide(actor=w["board"], review=own, approve=True)
    assert "another board member" in str(err.value)
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()
    # Another board member can, and the page shows the author a note, not buttons.
    page = _body(client, w["board"], reverse("vendor_review_moderation"))
    assert "another board member handles it" in page
    assert reverse("vendor_review_decide", args=[own.pk, "approve"]) not in page
    client.force_login(w["board"])
    response = client.post(reverse("vendor_review_decide", args=[own.pk, "approve"]))
    assert response.status_code == 302
    own.refresh_from_db()
    assert own.state == "pending"
    svc.decide(actor=w["board2"], review=own, approve=True)


def test_a_board_member_of_the_writers_household_is_also_refused(w):
    other_board = make_member(board=True, lots=[w["lot_a"]])
    review = _review(w)
    with pytest.raises(Exception):  # noqa: B017
        svc.decide(actor=other_board, review=review, approve=True)


def test_the_manager_sees_the_queue_but_cannot_decide(client, w):
    review = _review(w)
    page = _body(client, w["manager"], reverse("vendor_review_moderation"))
    assert "Acme Plumbing" in page
    assert reverse("vendor_review_decide", args=[review.pk, "approve"]) not in page
    client.force_login(w["manager"])
    assert (
        client.post(reverse("vendor_review_decide", args=[review.pk, "approve"])).status_code == 403
    )
    with pytest.raises(Exception):  # noqa: B017
        svc.decide(actor=w["manager"], review=review, approve=True)
    review.refresh_from_db()
    assert review.state == "pending"


def test_auditor_and_residents_cannot_decide(client, w):
    review = _review(w)
    for who in ("auditor", "owner_b", "tenant"):
        client.force_login(w[who])
        response = client.post(reverse("vendor_review_decide", args=[review.pk, "approve"]))
        assert response.status_code in (403, 404), who
    review.refresh_from_db()
    assert review.state == "pending"


def test_decision_through_the_page(client, w):
    review = _review(w)
    client.force_login(w["board2"])
    review.refresh_from_db()
    url = reverse("vendor_review_decide", args=[review.pk, "approve"])
    response = client.post(url, {"version": review.latest_revision_id})
    assert response.status_code == 302
    review.refresh_from_db()
    assert review.state == "approved"


# --- Edits, withdraw ---


def test_edit_of_an_approved_review_waits_and_the_old_version_stays_shown(client, w):
    review = _approved(w)
    svc.edit_review(
        actor=w["owner_a"], review=review, **{**WORK, "text": "Rewritten text that is long enough."}
    )
    review.refresh_from_db()
    assert review.state == "approved" and review.edit_waiting
    url = reverse("vendor_review_vendor", args=[review.vendor_id])
    body = _body(client, w["owner_b"], url)
    assert "Rewritten text" not in body and "cleaned up afterwards" in body
    # It is in the queue marked as an edit; approving it shows the new words.
    queue = _body(client, w["board2"], reverse("vendor_review_moderation"))
    assert "Edit of an approved review" in queue
    svc.decide(actor=w["board2"], review=review, approve=True)
    body = _body(client, w["owner_b"], url)
    assert "Rewritten text" in body and "cleaned up afterwards" not in body


def test_unticking_show_my_name_hides_it_at_once(client, w):
    """BUG-004: an edit that withdraws the name hides it before the board
    decides, and it stays hidden if the edit is declined."""
    review = _approved(w, show_identity=True)
    name = w["owner_a"].person.display_name
    named = f"{name}, {w['lot_a'].label}"
    url = reverse("vendor_review_vendor", args=[review.vendor_id])

    def resident_sees():
        review.refresh_from_db()
        return svc.writer_label(review, w["owner_b"]), _body(client, w["owner_b"], url)

    label, body = resident_sees()
    assert label == named and name in body
    svc.edit_review(actor=w["owner_a"], review=review, **{**WORK, "show_identity": False})
    review.refresh_from_db()
    assert review.edit_waiting
    label, body = resident_sees()
    assert label == "A homeowner" and name not in body and "A homeowner" in body
    assert svc.writer_label(review, w["board2"]) == named  # the board still sees who
    svc.decide(actor=w["board2"], review=review, approve=False, reason="Keep the old words")
    label, body = resident_sees()
    assert label == "A homeowner" and name not in body
    # Ticking it again, the name shows from an approved version.
    svc.edit_review(actor=w["owner_a"], review=review, **{**WORK, "show_identity": True})
    svc.decide(actor=w["board2"], review=review, approve=True)
    label, body = resident_sees()
    assert label == named and name in body


def test_declined_edit_keeps_the_approved_version(client, w):
    review = _approved(w)
    svc.edit_review(
        actor=w["owner_a"], review=review, **{**WORK, "text": "A worse, longer edit here."}
    )
    svc.decide(actor=w["board2"], review=review, approve=False, reason="Names a neighbor")
    review.refresh_from_db()
    assert review.state == "approved"
    body = _body(client, w["owner_b"], reverse("vendor_review_vendor", args=[review.vendor_id]))
    assert "cleaned up afterwards" in body and "worse, longer edit" not in body
    assert "Names a neighbor" in _body(client, w["owner_a"], reverse("vendor_review_mine"))


def test_a_declined_review_can_be_changed_and_sent_again(w):
    review = _review(w)
    svc.decide(actor=w["board2"], review=review, approve=False, reason="Too vague")
    svc.edit_review(actor=w["owner_a"], review=review, **WORK)
    review.refresh_from_db()
    assert review.state == "pending"
    assert ReviewRevision.objects.unscoped("t").filter(review=review).count() == 2


def test_versions_are_limited(w):
    review = _review(w)
    for _ in range(5):
        svc.edit_review(actor=w["owner_a"], review=review, **WORK)
    with pytest.raises(svc.ReviewError):
        svc.edit_review(actor=w["owner_a"], review=review, **WORK)


def test_one_user_cannot_edit_or_withdraw_another_users_review(client, w):
    review = _approved(w)
    with pytest.raises(Exception):  # noqa: B017
        svc.edit_review(actor=w["owner_b"], review=review, **WORK)
    with pytest.raises(Exception):  # noqa: B017
        svc.withdraw(actor=w["owner_b"], review=review)
    for who in ("owner_b", "board2", "tenant"):
        client.force_login(w[who])
        assert client.get(reverse("vendor_review_edit", args=[review.pk])).status_code in (
            403,
            404,
        ), who
        assert (
            client.post(reverse("vendor_review_action", args=[review.pk, "withdraw"])).status_code
            == 404
        ), who
    review.refresh_from_db()
    assert review.state == "approved"


def test_writer_withdraws_and_it_is_hidden_but_kept(client, w):
    review = _approved(w)
    client.force_login(w["owner_a"])
    assert (
        client.post(reverse("vendor_review_action", args=[review.pk, "withdraw"])).status_code
        == 302
    )
    review.refresh_from_db()
    assert review.state == "withdrawn"
    assert VendorReview.objects.unscoped("t").filter(pk=review.pk).exists()
    from community.models import ReviewWithdrawal

    withdrawal = ReviewWithdrawal.objects.unscoped("t").get(review=review)
    client.force_login(w["owner_b"])
    assert client.get(reverse("vendor_review_vendor", args=[review.vendor_id])).status_code == 404
    assert not svc.directory(w["owner_b"]).exists()
    with pytest.raises(AppendOnlyError):
        withdrawal.delete()


# --- Report and hide ---


def test_report_keeps_it_visible_until_the_board_hides_it(client, w):
    review = _approved(w)
    url = reverse("vendor_review_vendor", args=[review.vendor_id])
    client.force_login(w["owner_b"])
    response = client.post(
        reverse("vendor_review_report", args=[review.pk]), {"reason": "Names my kid"}
    )
    assert response.status_code == 302
    assert "cleaned up afterwards" in _body(client, w["tenant"], url)  # still visible
    queue = _body(client, w["board2"], reverse("vendor_review_moderation"))
    assert "Names my kid" in queue
    with pytest.raises(svc.ReviewError):
        svc.report(actor=w["owner_b"], review=review, reason="again")
    with pytest.raises(svc.ReviewError):
        svc.report(actor=w["owner_a"], review=review, reason="mine")  # its own writer
    with pytest.raises(svc.ReviewError):
        svc.decide_reports(actor=w["board2"], review=review, hide=True, reason="")
    svc.decide_reports(actor=w["board2"], review=review, hide=True, reason="Names a child")
    review.refresh_from_db()
    assert review.state == "hidden"
    client.force_login(w["owner_b"])
    assert client.get(url).status_code == 404  # no other reviews left
    assert "Names a child" in _body(client, w["owner_a"], reverse("vendor_review_mine"))


def test_the_board_can_keep_a_reported_review(w):
    review = _approved(w)
    svc.report(actor=w["owner_b"], review=review, reason="Disagree")
    svc.decide_reports(actor=w["board2"], review=review, hide=False)
    review.refresh_from_db()
    assert review.state == "approved"
    assert not svc.open_reports(w["board2"]).exists()


def test_a_review_nobody_reported_is_not_in_the_reports_queue(client, w):
    review = _approved(w)
    assert not svc.open_reports(w["board2"]).exists()
    page = _body(client, w["board2"], reverse("vendor_review_moderation"))
    assert "Reported" not in page.split("Reported reviews", 1)[0] and "No reports" in page
    from core import my_items

    assert [i for i in my_items.items_for(w["board2"]) if i.area == "Review moderation"] == []
    svc.report(actor=w["owner_b"], review=review, reason="Disagree")
    assert list(svc.open_reports(w["board2"])) == [review]


def test_a_report_of_a_review_not_showing_is_refused(w):
    review = _review(w)
    with pytest.raises(svc.ReviewError):
        svc.report(actor=w["owner_b"], review=review, reason="x")


# --- The vendor, search and duplicates ---


def test_did_you_mean_shows_close_matches_before_adding_a_new_business(client, w):
    _approved(w)
    client.force_login(w["owner_b"])
    data = {
        "new": "1",
        "name": "Acme Plumbing LLC",
        "trade": w["plumbing"].pk,
        "phone": "",
        "website": "",
        "service_area": "",
        "rating": 4,
        "work_kind": "Fixed a leak",
        "work_month": timezone.localdate().month,
        "work_year": timezone.localdate().year,
        "cost_band": "",
        "text": "Quick, tidy work and fair prices overall.",
        "hire_again": "yes",
    }
    response = client.post(reverse("vendor_review_write"), data)
    assert response.status_code == 200
    page = response.content.decode()
    assert "Did you mean" in page and "Acme Plumbing" in page
    assert CommunityVendor.objects.unscoped("t").count() == 1
    data["confirm_new"] = "on"
    assert client.post(reverse("vendor_review_write"), data).status_code == 302
    assert CommunityVendor.objects.unscoped("t").count() == 2


def test_find_first_search_and_suggestions(client, w):
    _approved(w)
    _approved(
        w, vendor=None, user=w["owner_b"], text="Totally different company, great work again."
    )
    page = _body(client, w["owner_b"], reverse("vendor_review_write") + "?q=acme")
    assert "Is it one of these" in page
    rows = client.get(reverse("vendor_review_suggest"), {"q": "plumb"}).json()["results"]
    assert rows and rows[0]["trade"] == "Plumbing" and "vendor=" in rows[0]["url"]
    assert client.get(reverse("vendor_review_suggest"), {"q": "a"}).json() == {"results": []}


def test_filters_by_trade_rating_and_search(client, w):
    _approved(w, rating=5)
    roofer = svc.create_vendor(
        actor=w["owner_b"], name="Top Roofs", trade=VendorTrade.objects.get(name="Roofing")
    )
    _approved(w, vendor=roofer, user=w["owner_b"], rating=2)
    lst = reverse("vendor_reviews")
    assert "Top Roofs" in _body(client, w["tenant"], lst)
    body = _body(client, w["tenant"], f"{lst}?trade={w['plumbing'].pk}")
    assert "Acme Plumbing" in body and "Top Roofs" not in body
    body = _body(client, w["tenant"], f"{lst}?rating=4")
    assert "Acme Plumbing" in body and "Top Roofs" not in body
    assert "Top Roofs" in _body(client, w["tenant"], f"{lst}?q=roof")


def test_rate_limit_for_new_reviews_is_a_rule(w):
    from community import services as community

    community.set_rule(
        key="vendor_reviews.per_day", value="1", citation="Board decision (test)", actor=SYSTEM
    )
    _review(w)
    with pytest.raises(svc.ReviewError):
        _review(w, vendor=None)


def test_input_is_validated(w):
    with pytest.raises(svc.ReviewError):
        _review(w, rating=9)
    with pytest.raises(svc.ReviewError):
        _review(w, text="short")
    with pytest.raises(svc.ReviewError):
        _review(w, worked_on=timezone.localdate().replace(day=1) + datetime.timedelta(days=62))
    with pytest.raises(svc.ReviewError):
        svc.create_vendor(
            actor=w["owner_a"], name="Evil", trade=w["plumbing"], website="javascript:alert(1)"
        )


# --- Merging ---


def test_merge_moves_reviews_names_become_aliases_and_old_links_redirect(client, w):
    one = _approved(w)
    two = _approved(
        w,
        vendor=svc.create_vendor(actor=w["owner_b"], name="Acme Plumbing Inc", trade=w["plumbing"]),
        user=w["owner_b"],
    )
    survivor, dup = one.vendor, two.vendor
    mail.outbox.clear()
    row = svc.merge(actor=w["board2"], survivor=survivor, entries=[dup], reason="Same business")
    assert row.reviews_moved == 1 and row.by == w["board2"]
    two.refresh_from_db(), dup.refresh_from_db()
    assert two.vendor_id == survivor.pk and two.original_vendor_id == dup.pk
    assert dup.merged_into_id == survivor.pk
    # The old page redirects; the old name still finds the survivor; one entry in the list.
    client.force_login(w["tenant"])
    response = client.get(reverse("vendor_review_vendor", args=[dup.pk]))
    assert response.status_code == 302 and response["Location"] == reverse(
        "vendor_review_vendor", args=[survivor.pk]
    )
    found = svc.directory(w["tenant"], q="Plumbing Inc")
    assert [v.pk for v in found] == [survivor.pk]
    assert "Also listed as: Acme Plumbing Inc" in _body(
        client, w["tenant"], reverse("vendor_review_vendor", args=[survivor.pk])
    )
    assert len(list(svc.directory(w["tenant"]))) == 1
    assert AuditEvent.objects.filter(action="vendor_review.merged").count() == 1
    assert VendorMerge.objects.count() == 1


def test_merge_is_one_board_member_and_not_a_resident_or_the_manager(client, w):
    a = _vendor(w)
    b = _vendor(w, name="Acme Plumbing Co", user=w["owner_b"])
    for who in ("manager", "owner_a", "tenant", "auditor"):
        client.force_login(w[who])
        response = client.post(
            reverse("vendor_review_merge"),
            {"entries": [a.pk, b.pk], "survivor": a.pk, "reason": "x", "confirm": "yes"},
        )
        assert response.status_code in (302, 403), who
        b.refresh_from_db()
        assert b.merged_into_id is None, who
    client.force_login(w["board2"])
    response = client.post(
        reverse("vendor_review_merge"),
        {"entries": [a.pk, b.pk], "survivor": a.pk, "reason": "Same", "confirm": "yes"},
    )
    assert response.status_code == 302
    b.refresh_from_db()
    assert b.merged_into_id == a.pk


def test_merge_needs_the_confirmation_and_a_reason(client, w):
    a = _vendor(w)
    b = _vendor(w, name="Acme Plumbing Co", user=w["owner_b"])
    client.force_login(w["board2"])
    client.post(
        reverse("vendor_review_merge"),
        {"entries": [a.pk, b.pk], "survivor": a.pk, "reason": "Same"},
    )
    b.refresh_from_db()
    assert b.merged_into_id is None
    with pytest.raises(svc.ReviewError):
        svc.merge(actor=w["board2"], survivor=a, entries=[b], reason="")
    with pytest.raises(svc.ReviewError):
        svc.merge(actor=w["board2"], survivor=a, entries=[a], reason="x")


def test_unmerge_sends_back_the_reviews_written_against_that_entry(w):
    one = _approved(w)
    dup_vendor = svc.create_vendor(
        actor=w["owner_b"], name="Acme Plumbing Inc", trade=w["plumbing"]
    )
    two = _approved(w, vendor=dup_vendor, user=w["owner_b"])
    third = svc.create_vendor(actor=w["owner_b"], name="A. Plumbing", trade=w["plumbing"])
    three = _approved(w, vendor=third, user=w["owner_b"])
    survivor = one.vendor
    svc.merge(actor=w["board2"], survivor=dup_vendor, entries=[third], reason="Same")
    svc.merge(actor=w["board2"], survivor=survivor, entries=[dup_vendor], reason="Same")
    for r in (one, two, three):
        r.refresh_from_db()
        assert r.vendor_id == survivor.pk
    svc.unmerge(actor=w["board2"], vendor=dup_vendor, reason="Different companies")
    for r in (one, two, three):
        r.refresh_from_db()
    assert one.vendor_id == survivor.pk
    # Reviews written against it, or against an entry merged into it, go back.
    assert two.vendor_id == dup_vendor.pk and three.vendor_id == dup_vendor.pk
    dup_vendor.refresh_from_db()
    assert dup_vendor.merged_into_id is None
    assert VendorMerge.objects.filter(kind="unmerge").count() == 1
    with pytest.raises(AppendOnlyError):
        VendorMerge.objects.first().delete()


def test_merge_records_cannot_be_changed(w):
    a, b = _vendor(w), _vendor(w, name="Acme Plumbing Co", user=w["owner_b"])
    row = svc.merge(actor=w["board2"], survivor=a, entries=[b], reason="Same")
    row.reason = "edited"
    with pytest.raises(AppendOnlyError):
        row.save()


def test_board_links_a_vendor_to_the_association_and_no_association_data_shows(client, w):
    from operations.models import Vendor

    review = _approved(w)
    with system_access("t"):
        assoc = Vendor.objects.create(name="Acme Plumbing (assoc)", notes="W-9 secret note")
    client.force_login(w["board2"])
    response = client.post(
        reverse("vendor_review_vendor_edit", args=[review.vendor_id]),
        {
            "name": "Acme Plumbing",
            "trade": w["plumbing"].pk,
            "phone": "(215) 555-0100",
            "website": "https://acme.example",
            "service_area": "Bucks County",
            "association_vendor": assoc.pk,
        },
    )
    assert response.status_code == 302, response.content[:500]
    body = _body(client, w["owner_b"], reverse("vendor_review_vendor", args=[review.vendor_id]))
    assert "also works for the association" in body.lower()
    assert "W-9" not in body and "secret note" not in body
    assert "(215) 555-0100" in body
    client.force_login(w["owner_b"])
    assert (
        client.get(reverse("vendor_review_vendor_edit", args=[review.vendor_id])).status_code == 403
    )


def test_trades_are_editable_by_the_board_only(client, w):
    client.force_login(w["board2"])
    client.post(reverse("vendor_review_trade"), {"name": "Gutter cleaning"})
    assert VendorTrade.objects.filter(name="Gutter cleaning", active=True).exists()
    client.force_login(w["owner_a"])
    assert client.post(reverse("vendor_review_trade"), {"name": "Nope"}).status_code == 403
    assert not VendorTrade.objects.filter(name="Nope").exists()


# --- Scoping, audit, feature switch ---


def test_models_refuse_unscoped_reads(w):
    _review(w)
    with pytest.raises(UnscopedQueryError):
        list(VendorReview.objects.all())
    with pytest.raises(UnscopedQueryError):
        list(CommunityVendor.objects.all())
    with pytest.raises(UnscopedQueryError):
        list(ReviewRevision.objects.all())


def test_audit_carries_ids_only(w):
    review = _review(w)
    svc.decide(actor=w["board2"], review=review, approve=False, reason="Secret reason words here")
    svc.report  # noqa: B018 - referenced for the import
    for event in AuditEvent.objects.filter(action__startswith="vendor_review."):
        text = str(event.metadata)
        assert "Secret reason" not in text and "Acme" not in text and "water heater" not in text


def test_feature_off_gives_404_and_no_menu_entry(client, w):
    review = _approved(w)
    client.force_login(w["owner_b"])
    assert "Vendor reviews" in client.get(reverse("home")).content.decode()
    features.set_feature("vendor_reviews", False, actor=SYSTEM)
    for url in (
        reverse("vendor_reviews"),
        reverse("vendor_review_vendor", args=[review.vendor_id]),
        reverse("vendor_review_write"),
        reverse("vendor_review_mine"),
        reverse("vendor_review_suggest"),
    ):
        assert client.get(url).status_code == 404, url
    assert "Vendor reviews" not in client.get(reverse("home")).content.decode()
    client.force_login(w["board2"])
    assert client.get(reverse("vendor_review_moderation")).status_code == 404
    assert client.get(reverse("vendor_review_merge")).status_code == 404
    assert "Review moderation" not in client.get(reverse("home")).content.decode()


def test_feature_is_off_by_default_and_in_the_setup_wizard(client, w):
    assert features.BY_KEY["vendor_reviews"].default is False
    FeatureSetting.objects.filter(key="vendor_reviews").delete()
    assert not features.enabled("vendor_reviews")
    board = make_member(board=True)
    client.force_login(board)
    page = client.get(reverse("setup_step", args=["features"])).content.decode()
    assert 'name="feature__vendor_reviews"' in page
    # Off: its step is not part of setup and shows no settings (owner
    # 2026-12-02); its switch is offered there and on the Features step.
    step = client.get(reverse("setup_step", args=["vendor_reviews"]))
    assert step.status_code == 200
    assert 'data-testid="setup-step-off"' in step.content.decode()
    assert "New vendor reviews each person may write in a day" not in step.content.decode()
    assert 'name="feature__vendor_reviews"' in step.content.decode()


# --- My items and Decisions waiting for you ---


def test_moderation_items_in_my_items_and_decisions_waiting(client, w):
    from core import batch_decisions, my_items

    review = _review(w)
    mine = [i for i in my_items.items_for(w["board2"]) if i.area == "Review moderation"]
    assert len(mine) == 1 and mine[0].decision == ("vendor_review", review.pk)
    assert [i for i in my_items.items_for(w["owner_b"]) if i.area == "Review moderation"] == []
    assert [i for i in my_items.items_for(w["manager"]) if i.area == "Review moderation"] == []
    row = next(r for r in batch_decisions.waiting(w["board2"]) if r["kind"] == "vendor_review")
    out = batch_decisions.record_all(
        [batch_decisions.Decision("vendor_review", review.pk, "approve", "", row["seen"])],
        fresh=True,
        actor=w["board2"],
    )
    assert out[0].ok
    review.refresh_from_db()
    assert review.state == "approved"


def test_own_review_is_not_a_waiting_item_for_its_writer(w):
    from core import my_items

    _review(w, user=w["board"], vendor=None)
    assert [i for i in my_items.items_for(w["board"]) if i.area == "Review moderation"] == []
    assert len([i for i in my_items.items_for(w["board2"]) if i.area == "Review moderation"]) == 1


# --- The disclaimer, guidelines and phone layout ---

NOTICE_START = "About these reviews:"
NOTICE_END = "Please make your own inquiries before hiring anyone."


def _flat(html: str) -> str:
    import html as h
    import re

    return re.sub(r"\s+", " ", h.unescape(re.sub(r"<[^>]+>", " ", html)))


def test_the_disclaimer_is_on_the_list_each_vendor_page_the_form_and_the_moderation_page(client, w):
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    profile.legal_name = "Maple Hollow Homeowners' Association"
    profile.save()
    review = _approved(w)
    pages = {
        "list": reverse("vendor_reviews"),
        "vendor": reverse("vendor_review_vendor", args=[review.vendor_id]),
        "form (find)": reverse("vendor_review_write"),
        "form": reverse("vendor_review_write") + f"?vendor={review.vendor_id}",
        "moderation": reverse("vendor_review_moderation"),
    }
    for name, url in pages.items():
        who = "board2" if name == "moderation" else "owner_b"
        text = _flat(_body(client, w[who], url))
        assert NOTICE_START in text and NOTICE_END in text, name
        assert (
            "not the views of Maple Hollow Homeowners' Association, its Board of Directors" in text
        ), name
        assert "The Association does not endorse, recommend or guarantee any business" in text, name
        assert "does not verify what they say" in text, name
    # The guidelines are on the form and the moderation page.
    for url, who in ((pages["form"], "owner_b"), (pages["moderation"], "board2")):
        text = _flat(_body(client, w[who], url))
        assert "Nothing about neighbors." in text and "No personal attacks" in text


def test_the_disclaimer_has_one_source():
    from pathlib import Path

    from django.conf import settings

    root = Path(settings.BASE_DIR)
    hits = [
        str(p.relative_to(root))
        for p in list((root / "templates").rglob("*.html"))
        + list((root / "community").glob("*.py"))
        if "Reviews are written by individual residents" in p.read_text()
    ]
    assert hits == ["templates/partials/vendor_review_notice.html"]


def test_pages_use_cards_not_wide_tables_and_44px_taps():
    from pathlib import Path

    from django.conf import settings

    root = Path(settings.BASE_DIR)
    for path in (root / "templates/community").glob("vendor_review*.html"):
        assert "<table" not in path.read_text(), path.name
    css = (root / "static/css/site.css").read_text()
    assert "min-height: 44px" in css.split("Community vendor reviews (D140)")[1]


def test_pages_render_at_phone_width_markup(client, w):
    review = _approved(w)
    for url in (
        reverse("vendor_reviews"),
        reverse("vendor_review_vendor", args=[review.vendor_id]),
        reverse("vendor_review_mine"),
    ):
        html = _body(client, w["owner_a"], url)
        assert 'name="viewport"' in html
        assert "style=" not in html.split("<main", 1)[-1], url  # CSP: no inline styles


def test_the_form_is_grouped_in_sections_with_compact_choices(client, w):
    """Owner 2026-12-17: full-width section headings, short pairs side by side, the rating and
    "hire again" as one row of choices each, the guidelines beside the review text and the
    photo beside its description; no field sits alone beside a heading."""
    html = _body(client, w["owner_b"], reverse("vendor_review_write") + "?new=1&name=Acme")
    form = html.split('data-testid="review-form"', 1)[1].split("</form>", 1)[0]
    assert 'class="form-grid cols-3 review-form"' in html  # the shared three-column grid
    assert form.count('class="form-section"') == 2  # The business, Your review
    assert '<div class="field-pair">' in form
    pair = form.split('<div class="field-pair">', 1)[1]
    assert pair.index('name="work_month"') < pair.index('name="work_year"') < pair.index("</div>\n")
    for name in ("rating", "hire_again"):
        fieldset = form.split(f'id="id_{name}"', 1)[1].split("</fieldset>", 1)[0]
        assert '<div class="choice-row">' in fieldset and 'class="choice"' in fieldset
    # The guidelines come right after the review text; the description right after the photo.
    assert (
        form.index('name="text"')
        < form.index("Review guidelines")
        < form.index('name="show_identity"')
    )
    assert form.index('name="photo"') < form.index('name="photo_caption"')
    from pathlib import Path

    from django.conf import settings

    css = (Path(settings.BASE_DIR) / "static/css/site.css").read_text()
    assert ".form-grid.cols-3 { grid-template-columns: repeat(3, minmax(0, 1fr))" in css


def test_the_form_keeps_choices_and_shows_errors_in_the_new_layout(client, w):
    client.force_login(w["owner_b"])
    data = {"new": "1", "name": "Acme", "trade": w["plumbing"].pk, "rating": 4, "text": ""}
    response = client.post(reverse("vendor_review_write"), data)
    assert response.status_code == 200
    page = response.content.decode()
    rating = page.split('id="id_rating"', 1)[1].split("</fieldset>", 1)[0]
    assert 'value="4"' in rating and "checked" in rating.split('value="4"', 1)[1].split(">", 1)[0]
    hire = page.split('id="id_hire_again"', 1)[1].split("</fieldset>", 1)[0]
    assert "has-error" in page.split('id="id_hire_again"', 1)[0].rsplit("<fieldset", 1)[1]
    assert "This field is required" in hire


def test_moderation_reasons_sit_beside_their_buttons(client, w):
    _approved(w)  # a review in the queue is not needed: the trades use the same rows
    html = _body(client, w["board2"], reverse("vendor_review_moderation"))
    main = html.split("<main", 1)[1]
    assert 'class="form-grid"' not in main
    assert main.count('class="decide-row"') >= 2  # each trade and "Add a trade"
