"""The resale certificate's "Before it can be issued" links each item to where it is set,
and what the board knows on the day is answered on each certificate (D-NEEDS, owner
2026-12-12). Fictional data only."""

from __future__ import annotations

import re

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from community.models import CommunityProfile, Role
from community.tests.factories import make_member
from core.needs import Need
from core.workflow import WorkflowError
from ledger import resale, services
from ledger.tests.test_resale_issue import (  # noqa: F401  (fixtures)
    _answer_all,
    _answer_certificate,
    _at_high_security_level,
    _governing,
    _insurance,
    _issue,
    _rules_before_0870,
    no_network,
    ready,
    w,
)

pytestmark = pytest.mark.django_db

NEEDS_BOX = re.compile(r'data-testid="resale-issue-needs".*?</ul>', re.S)


def _fresh(world):
    return services.request_resale(
        lot=world["lot"], requester_name="Pat (test)", actor=world["owner"]
    )


def _box(client, obj) -> str:
    page = client.get(reverse("resale_detail", args=[obj.pk])).content.decode()
    m = NEEDS_BOX.search(page)
    assert m, "the Before it can be issued box is missing"
    return m.group(0)


def test_with_nothing_set_every_settable_item_is_a_need_with_a_working_link(client, w):  # noqa: F811
    """The owner's screenshot: nothing set. Every item that can be set somewhere links to
    that page, and the field it names is on it."""
    _governing(w["board"], details=False)
    obj = _fresh(w)
    problems = resale.issue_problems(obj, w["treasurer"])
    plain = [p for p in problems if not isinstance(p, Need)]
    assert plain == [], f"items with nowhere to set them: {plain}"
    client.force_login(w["treasurer"])
    for need in problems:
        url, _hash, anchor = need.url().partition("#")
        page = client.get(url)
        assert page.status_code == 200, f"{need}: {need.url()} gave {page.status_code}"
        if anchor:
            assert f'id="{anchor}"' in page.content.decode(), f"{need}: no #{anchor} on {url}"


def test_the_board_sees_set_it_links(client, w):  # noqa: F811
    obj = _fresh(w)
    client.force_login(w["treasurer"])
    box = _box(client, obj)
    links = re.findall(r'<a href="([^"]+)" class="need-link" data-need="(\w+)"', box)
    places = {p for _u, p in links}
    assert {"rules", "letters", "renewals", "setup_documents", "resale"} <= places
    assert any(u.endswith("#field-resale_restraints") for u, _p in links)
    assert any(u.endswith("#rule-resale.cert.voting") for u, _p in links)
    # The certificate's own answers are on this page: the link is the anchor alone.
    assert any(u == "#cert-judgments" for u, _p in links)
    assert any(u == "#cert-unit_conditions_answer" for u, _p in links)


def test_the_manager_is_told_who_sets_what_they_cannot(client, w):  # noqa: F811
    manager = make_member(roles=[Role.MANAGER])
    obj = _fresh(w)
    client.force_login(manager)
    box = _box(client, obj)
    # Letters and certificates and Community settings are the board's.
    assert 'data-need="letters">Only board members can set this.' in box
    assert reverse("letters_settings") not in box
    assert reverse("community_settings") not in box
    # The certificate's own answers are the manager's to give.
    assert 'href="#cert-judgments"' in box


def test_the_owner_sees_no_list_and_cannot_answer(client, w):  # noqa: F811
    obj = _fresh(w)
    client.force_login(w["owner"])
    page = client.get(reverse("resale_detail", args=[obj.pk])).content.decode()
    assert "resale-issue-needs" not in page and "resale-answers" not in page
    client.post(
        reverse("resale_detail", args=[obj.pk]), {"section": "answers", "judgments": "x (test)"}
    )
    obj.refresh_from_db()
    assert obj.judgments == ""


def test_another_owner_cannot_open_the_request(client, w):  # noqa: F811
    other = make_member(lots=[])
    obj = _fresh(w)
    client.force_login(other)
    assert client.get(reverse("resale_detail", args=[obj.pk])).status_code == 404


# --- Answered on each certificate ---------------------------------------------------------------


def test_the_day_to_day_answers_are_no_longer_standing_settings(client, w):  # noqa: F811
    from community.rules import REGISTRY, RETIRED

    for key in (
        "resale.cert.termination",
        "resale.cert.gov_requirements",
        "resale.cert.hazardous",
    ):
        assert key not in REGISTRY and key in RETIRED
    client.force_login(w["board"])
    page = client.get(reverse("letters_settings")).content.decode()
    for name in ("resale_other_fees", "resale_reserve_designations", "resale_judgments"):
        assert f'name="{name}"' not in page
    assert 'name="resale_restraints"' in page and 'name="resale_leaseholds"' in page


def test_issue_is_refused_until_the_certificate_is_answered(w):  # noqa: F811
    _answer_all(w["board"])
    _insurance(w["board"])
    _governing(w["board"])
    obj = _fresh(w)
    services.save_disclosures(obj, "", actor=w["treasurer"], unit_answer="none_known")
    obj.refresh_from_db()
    problems = resale.issue_problems(obj, w["treasurer"])
    assert {p.anchor for p in problems} == {
        f"cert-{f}"
        for f in (
            "other_fees",
            "reserve_designations",
            "judgments",
            "area_gov_answer",
            "hazardous_answer",
            "termination_answer",
        )
    }
    with pytest.raises(WorkflowError):
        _issue(obj, w["treasurer"])
    _answer_certificate(obj, w["treasurer"])
    assert resale.issue_problems(obj, w["treasurer"]) == []


def test_the_answers_print_on_the_certificate(ready):  # noqa: F811
    obj = ready["obj"]
    _answer_certificate(
        obj,
        ready["treasurer"],
        judgments="Smith v. Association, pending (test)",
        termination_answer="outstanding",
        termination="Termination agreement sent to owners June 1 (test)",
    )
    facts = resale.facts(obj)
    assert facts.judgments == "Smith v. Association, pending (test)"
    assert facts.termination == "outstanding"
    assert facts.termination_details == "Termination agreement sent to owners June 1 (test)"
    assert facts.gov_requirements == "none_known" and facts.hazardous == "none_known"


def test_saving_is_audited_and_a_bad_choice_refused(ready):  # noqa: F811
    obj = ready["obj"]
    before = AuditEvent.objects.filter(action="resale.disclosures_saved").count()
    _answer_certificate(obj, ready["treasurer"], judgments="None")
    assert AuditEvent.objects.filter(action="resale.disclosures_saved").count() == before + 1
    with pytest.raises(services.LedgerError):
        services.save_disclosures(
            obj, "", actor=ready["treasurer"], answers={"hazardous_answer": "maybe"}
        )


def test_details_are_dropped_when_the_answer_needs_none(ready):  # noqa: F811
    obj = ready["obj"]
    _answer_certificate(obj, ready["treasurer"], hazardous_answer="none_known", hazardous="x")
    assert obj.hazardous == ""


def test_the_next_certificate_starts_from_the_last_ones_answers(client, ready, no_network):  # noqa: F811
    obj = ready["obj"]
    _answer_certificate(obj, ready["treasurer"], judgments="Smith v. Association (test)")
    _issue(obj, ready["treasurer"])
    nxt = _fresh(ready)
    values, source = resale.prefill(nxt)
    assert values["judgments"] == "Smith v. Association (test)"
    assert source.startswith(f"certificate {obj.number_label}, issued ")
    # Shown on the form, not saved: Issue still needs the board to save them.
    client.force_login(ready["treasurer"])
    page = client.get(reverse("resale_detail", args=[nxt.pk])).content.decode()
    assert 'data-testid="resale-prefilled"' in page
    assert "Smith v. Association (test)</textarea>" in page
    nxt.refresh_from_db()
    assert not resale.answered(nxt)
    assert any(p.anchor == "cert-judgments" for p in resale.issue_problems(nxt))


def test_the_first_certificate_starts_from_the_old_settings(w):  # noqa: F811
    profile = CommunityProfile.get()
    profile.resale_judgments = "None"
    profile.resale_other_fees = "Transfer fee $100 (test)"
    profile.save()
    from community.models import GoverningRule
    from core.scoping import system_access

    with system_access("test: an old standing answer"):
        GoverningRule.objects.create(
            key="resale.cert.hazardous", value="none_known", citation="Board (test)"
        )
    values, source = resale.prefill(_fresh(w))
    assert values["judgments"] == "None"
    # Item 3 always starts from today's Fees and fines schedule (D-FEES).
    from ledger import fee_schedule

    assert values["other_fees"] == fee_schedule.certificate_text()
    assert values["hazardous_answer"] == "none_known"
    assert source


def test_answers_change_after_issue_only_for_a_correction(ready, no_network):  # noqa: F811
    """0.107.0 (D-RESALE-CORRECT): an issued certificate's answers may be
    changed for a corrected certificate; the issued copy never changes, and
    a canceled request's answers never do."""
    obj = ready["obj"]
    _issue(obj, ready["treasurer"])
    stored = services.issued_certificate(obj)
    with stored.file.open("rb") as fh:
        before = fh.read()
    services.save_disclosures(
        obj, "", actor=ready["treasurer"], answers={"judgments": "Changed (test)"}
    )
    obj.refresh_from_db()
    assert obj.state == "issued" and obj.judgments == "Changed (test)"
    assert services.issued_certificate(obj).pk == stored.pk
    with stored.file.open("rb") as fh:
        assert fh.read() == before
    other = services.request_resale(
        lot=ready["lot"], requester_name="Again (test)", actor=ready["owner"]
    )
    services.RESALE.apply(other, "cancel", actor=ready["treasurer"], note="Duplicate (test)")
    with pytest.raises(services.LedgerError):
        services.save_disclosures(
            other, "", actor=ready["treasurer"], answers={"judgments": "None"}
        )
