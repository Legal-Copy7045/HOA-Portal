"""Approving pending the township permit (owner 2026-12-12).

The owner, voting on a request with a permit already uploaded, was told to
"Say which township permit(s) the owner must upload" with no visible place to
say it: the permits went in the unlabelled Conditions box. Now the vote form
has its own box for them, shown only with that choice and saying what is on
file; left blank it names the permits the board's rules still need, and a
permit already on file is never asked for again."""

import pytest
from django.urls import reverse

from arc import services
from arc.models import ArcState, Decision
from arc.tests import test_arc, test_permit_required
from arc.tests.test_permit_required import _page, _req, _upload
from arc.views import DecisionForm

pytestmark = pytest.mark.django_db

w = test_arc.w
kinds = test_permit_required.kinds


def _post(client, user, req, **data):
    client.force_login(user)
    return client.post(reverse("arc_decide", args=[req.pk, "decision"]), data, follow=True)


def test_left_blank_it_asks_for_the_required_permits_still_missing(w, kinds):
    req = _req(w, ["Fence", "Shed"], {"Shed": "150"})
    _upload(req, w["owner"], kind="Fence")
    services.decide(req, outcome=ArcState.APPROVED_PENDING_PERMIT, actor=w["reviewer"])
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED_PENDING_PERMIT
    # Owner 2026-12-14: not an approval: no decision, the owner is asked.
    assert not Decision.objects.filter(request=req).exists()
    assert services.permits_requested(req) == "Upload the township permit for Shed."


def test_a_permit_already_on_file_is_never_asked_for_again(w, kinds):
    req = _req(w, ["Fence"])
    _upload(req, w["owner"])
    with pytest.raises(services.ArcError, match="already on file, so you can approve outright"):
        services.decide(req, outcome=ArcState.APPROVED_PENDING_PERMIT, actor=w["reviewer"])
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW
    # Naming another permit is still allowed.
    services.decide(
        req,
        outcome=ArcState.APPROVED_PENDING_PERMIT,
        conditions="The electrical permit for the lights",
        actor=w["reviewer"],
    )
    req.refresh_from_db()
    assert services.permits_requested(req) == "The electrical permit for the lights"


def test_with_no_permit_rule_the_permit_must_be_named(w, kinds):
    req = _req(w, ["Paint"])
    with pytest.raises(services.ArcError, match="Township permit\\(s\\) the owner must still"):
        services.decide(req, outcome=ArcState.APPROVED_PENDING_PERMIT, actor=w["reviewer"])


def test_blank_votes_agree_on_the_same_wording(w, kinds):
    from community import services as community
    from community.tests.factories import make_member
    from core.policy import SYSTEM

    community.set_rule(
        key="arc.approvals_required", value="2", citation="Declaration §9.3", actor=SYSTEM
    )
    community.set_rule(
        key="arc.return_votes_required", value="2", citation="Board resolution", actor=SYSTEM
    )
    second = make_member(roles=["arc_reviewer"])
    req = _req(w, ["Fence"])
    pending = services.decide(req, outcome=ArcState.APPROVED_PENDING_PERMIT, actor=w["reviewer"])
    assert not pending
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW
    services.decide(req, outcome=ArcState.APPROVED_PENDING_PERMIT, actor=second)
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED_PENDING_PERMIT
    assert services.permits_requested(req) == "Upload the township permit for Fence."


def test_the_form_has_a_labelled_permits_box_shown_only_with_its_choice(client, w, kinds):
    req = _req(w, ["Fence"])
    page = _page(client, w["reviewer"], req)
    assert "Township permit(s) the owner must still upload" in page
    assert 'data-show-if="outcome=approved_pending_permit"' in page
    assert 'data-show-if="outcome=approved_with_conditions"' in page
    assert "/static/js/forms.js" in page  # what shows and hides the two boxes
    assert "Leave blank to ask for the permit the board's rules require: Fence." in page
    _upload(req, w["owner"], name="fence-permit.pdf")
    page = _page(client, w["reviewer"], req)
    assert "already on file (fence-permit.pdf), so you can choose Approve instead" in page


def test_the_permits_box_is_stored_as_the_conditions(client, w, kinds):
    req = _req(w, ["Fence"])
    _post(
        client,
        w["reviewer"],
        req,
        outcome=ArcState.APPROVED_PENDING_PERMIT,
        permits_needed="Township fence permit",
        conditions="stale text from the other box",
    )
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED_PENDING_PERMIT
    assert services.permits_requested(req) == "Township fence permit"


def test_a_hidden_conditions_box_never_carries_into_another_outcome():
    form = DecisionForm(
        {"outcome": ArcState.DENIED, "reasons": "No", "conditions": "stale", "permits_needed": "x"}
    )
    assert form.is_valid()
    assert form.cleaned_data["conditions"] == ""
    assert "permits_needed" not in form.cleaned_data
    form = DecisionForm({"outcome": ArcState.APPROVED_WITH_CONDITIONS, "conditions": "Keep 4 ft"})
    assert form.is_valid() and form.cleaned_data["conditions"] == "Keep 4 ft"


def test_the_refusal_names_the_box_on_the_page(client, w, kinds):
    req = _req(w, ["Fence"])
    _upload(req, w["owner"])
    page = _post(
        client, w["reviewer"], req, outcome=ArcState.APPROVED_PENDING_PERMIT
    ).content.decode()
    assert "already on file, so you can approve outright" in page
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW


# --- The decision email line on the Decisions card (owner 2026-12-12) -----------------------


def test_an_approval_for_owners_on_paper_says_not_emailed(client, w, kinds):
    from arc import notify

    req = _req(w, ["Paint"])
    decision = services.decide(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    line = notify.unsent_for(req, w["reviewer"])[decision.pk]
    assert line["label"] == "Not emailed" and "on paper" in line["text"]
    page = _page(client, w["reviewer"], req)
    assert "worker" not in page.split('data-testid="decision-delivery"', 1)[1][:600]
    assert "Not emailed" in page and "Mail the letter once" in page


def test_an_email_due_says_sending_then_late_with_the_background_state(w, kinds):
    import datetime
    from unittest import mock

    from django.utils import timezone

    from arc import notify
    from core.models import Heartbeat

    req = _req(w, ["Paint"])
    decision = services.decide(
        req, outcome=ArcState.DENIED, reasons="Too bright", citation="§9.3", actor=w["reviewer"]
    )
    assert notify.unsent_for(req, w["reviewer"])[decision.pk]["label"] == "Sending"
    later = timezone.now() + datetime.timedelta(minutes=notify.EMAIL_DUE_MINUTES + 1)
    with mock.patch("django.utils.timezone.now", return_value=later):
        line = notify.unsent_for(req, w["reviewer"])[decision.pk]
        assert line["label"] == "Not sent yet" and "has stopped" in line["text"]
        Heartbeat.objects.update_or_create(name="worker", defaults={"at": later})
        line = notify.unsent_for(req, w["reviewer"])[decision.pk]
        assert line["label"] == "Not sent yet" and "is running" in line["text"]
    # The applicant and anyone else never see it.
    assert notify.unsent_for(req, w["owner"]) == {}
    assert notify.unsent_for(req, w["stranger"]) == {}


def test_permits_help_escapes_typed_names():
    """Full check 2026-12-17 EXP-001: the permits box's help is shown as
    markup, so board-typed project-type names and file names are escaped."""
    from types import SimpleNamespace

    from arc.views import _permits_help

    bad = '<a href="//evil.example">Fence</a>'
    state = {
        "names": [bad],
        "missing": [bad],
        "required": True,
        "files": [SimpleNamespace(original_filename="<b>permit</b>.pdf", counts=True)],
    }
    text = _permits_help(state)
    assert "<a" not in text and "<b>" not in text
    assert "&lt;a href=&quot;//evil.example&quot;&gt;Fence&lt;/a&gt;" in text
    assert "&lt;b&gt;permit&lt;/b&gt;.pdf" in text
    state["missing"] = []
    assert "<a" not in _permits_help(state)
