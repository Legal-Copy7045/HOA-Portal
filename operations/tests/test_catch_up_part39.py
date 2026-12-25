"""Catch-up after 0.179.7 (#606): an approval of a vendor counts for the version it was given
for. Fictional data only."""

from __future__ import annotations

import pytest
from django.core import mail
from django.urls import reverse

from core.scoping import system_access
from operations import vendor_onboarding as vo
from operations import volunteer_calls as calls
from operations.models import RoundStatus, Vendor
from operations.tests.test_catch_up_part37 import _round
from operations.tests.test_vendor_no_form import _client
from operations.tests.test_vendor_no_form import w as w
from operations.tests.test_vendor_onboarding import fill_and_submit, fresh_request, invite
from operations.tests.test_volunteer_kinds import (  # noqa: F401
    _ask,
    _feature_on,
    _on_list,
    _person,
    _subjects_to,
    board,
    chair,
    grounds,
    helpers_list,
    neighbor,
    owner,
)

pytestmark = pytest.mark.django_db


def _approve(rnd, who, **more):
    return vo.approve(rnd, actor=who, request=fresh_request(who), **more)


def test_an_approval_of_an_earlier_version_no_longer_counts(w, monkeypatch):
    monkeypatch.setattr(vo, "approvals_needed", lambda *a, **k: 2)
    rnd = _round(w)
    _approve(rnd, w["b1"])
    last = vo.latest_submission(rnd)
    assert vo.approvers(last) == {w["b1"].pk}
    with pytest.raises(vo.OnboardingError, match="You have approved"):
        _approve(rnd, w["b1"])
    Vendor.objects.filter(pk=rnd.vendor_id).update(name="Another Name (demo)")
    assert not vo.approvers(last)
    page = _client(w["b2"]).get(reverse("vendor_onboarding_review", args=[rnd.pk]))
    assert "no longer counts" in page.content.decode()
    _approve(rnd, w["b2"])
    rnd.refresh_from_db()
    assert rnd.status == RoundStatus.SUBMITTED  # nobody else approved this version
    _approve(rnd, w["b1"])  # who may read it again and approve
    rnd.refresh_from_db()
    assert rnd.status == RoundStatus.APPROVED
    # A finished request keeps its approvals, whatever changes in the record later.
    Vendor.objects.filter(pk=rnd.vendor_id).update(name="Corrected Name (demo)")
    assert vo.approvers(vo.latest_submission(rnd)) == {w["b1"].pk, w["b2"].pk}


def test_an_approval_of_a_vendor_with_the_form_ends_with_a_new_name_or_email(w, monkeypatch):
    """0.183.1 review: the form's answers never replace the vendor's name or email address."""
    monkeypatch.setattr(vo, "approvals_needed", lambda *a, **k: 2)
    _vendor, rnd = invite(w)
    fill_and_submit(rnd)
    rnd.refresh_from_db()
    _approve(rnd, w["b1"])
    last = vo.latest_submission(rnd)
    Vendor.objects.filter(pk=rnd.vendor_id).update(phone="555-0100")
    assert vo.approvers(last) == {w["b1"].pk}  # approving puts the form's number over it
    Vendor.objects.filter(pk=rnd.vendor_id).update(email="another@example.com")
    assert not vo.approvers(last)


def test_an_approval_given_before_versions_were_kept_still_counts(w, monkeypatch):
    from operations.models import OnboardingDecision

    monkeypatch.setattr(vo, "approvals_needed", lambda *a, **k: 2)
    rnd = _round(w)
    last = vo.latest_submission(rnd)
    OnboardingDecision.objects.create(submission=last, decision="approve", decided_by=w["b1"])
    assert vo.approvers(last) == {w["b1"].pk}
    with pytest.raises(vo.OnboardingError, match="You have approved"):
        _approve(rnd, w["b1"])


def test_a_page_opened_before_the_version_was_sent_along_is_read_again(w):
    rnd = _round(w)
    url = reverse("vendor_onboarding_action", args=[rnd.pk, "approve"])
    said = _client(w["b1"]).post(url, {"note": "Fine"}, follow=True).content.decode()
    assert "changed after this page opened" in said
    assert not vo.approvers(vo.latest_submission(rnd))


@pytest.mark.usefixtures("fixed_day")
def test_the_runners_hear_again_once_a_removed_helpers_place_is_filled(
    helpers_list,  # noqa: F811
    owner,  # noqa: F811
    neighbor,  # noqa: F811
    chair,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    """#609 point 3."""
    _on_list(helpers_list, owner, neighbor)
    call = _ask(helpers_list, chair)
    with django_capture_on_commit_callbacks(execute=True):
        calls.answer(call, come=True, actor=owner)
    with django_capture_on_commit_callbacks(execute=True):
        calls.remove_helper(helpers_list, person_id=_person(owner).pk, actor=chair)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        calls.answer(call, come=True, actor=neighbor)
    assert any("Enough helpers" in s for s in _subjects_to(chair))


@pytest.mark.usefixtures("fixed_day")
def test_a_request_opened_while_someone_is_taken_off_keeps_no_yes_of_theirs(
    helpers_list,  # noqa: F811
    owner,  # noqa: F811
    chair,  # noqa: F811
    monkeypatch,
):
    """#609 point 8: it was not among the requests looked at first."""
    _on_list(helpers_list, owner)
    call = _ask(helpers_list, chair)
    calls.answer(call, come=True, actor=owner)
    real, looked = calls.calls, []

    def calls_of(activity, **kwargs):
        looked.append(1)
        return [] if len(looked) == 1 else real(activity, **kwargs)

    monkeypatch.setattr(calls, "calls", calls_of)
    calls.remove_helper(helpers_list, person_id=_person(owner).pk, actor=chair)
    with system_access("t"):
        assert calls.coming(call) == []
