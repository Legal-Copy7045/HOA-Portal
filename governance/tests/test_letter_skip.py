"""Not sending the Annual Board Letter for a year (owner 2026-12-15,
D-LETTER-SKIP): the board records why, nothing asks for that year's letter
any more, a letter already started is read only, and the board can send it
after all. The choice is append-only and audited with ids only."""

from __future__ import annotations

import json

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import make_member
from core.append_only import AppendOnlyError
from governance import presidents_letter as service
from governance.models_letter import LetterSkip, LetterState, PresidentsLetter
from governance.tests import test_presidents_letter as base
from governance.tests.test_presidents_letter import FY, _approved, _president, _ready

# The Annual Board Letter's world, built once for this module too.
letter_world = base.letter_world
w = base.w

pytestmark = pytest.mark.django_db

REASON = "Covered in the annual meeting packet"


def _titles(user) -> list[str]:
    from core.my_items import items_for

    return [i.title for i in items_for(user)]


def test_skipping_a_year_stops_my_items_asking_to_write_it(w):
    assert f"Write the Annual Board Letter for {FY}" in _titles(w["pres"])
    row = service.skip_year(FY, reason=f"  {REASON}  ", actor=w["pres"])
    assert row.reason == REASON and row.skipped and row.decided_by == w["pres"]
    assert f"Write the Annual Board Letter for {FY}" not in _titles(w["pres"])
    assert service.skip_for(FY) == row
    assert list(service.skipped_years()) == [FY]
    # Starting it is refused until the board sends it after all.
    with pytest.raises(service.LetterError, match="chose not to send"):
        service.start(FY, actor=w["pres"])
    service.unskip_year(FY, actor=w["other"])
    assert service.skip_for(FY) is None
    assert f"Write the Annual Board Letter for {FY}" in _titles(w["pres"])
    assert service.start(FY, actor=w["pres"]).fiscal_year == FY


def test_a_reason_is_required_and_kept_short(w):
    with pytest.raises(service.LetterError, match="Say why"):
        service.skip_year(FY, reason="   ", actor=w["pres"])
    with pytest.raises(service.LetterError, match="under 500"):
        service.skip_year(FY, reason="x" * 501, actor=w["pres"])
    with pytest.raises(service.LetterError, match="fiscal year that has ended"):
        service.skip_year(2999, reason=REASON, actor=w["pres"])
    assert not LetterSkip.objects.exists()


def test_skipping_twice_or_unskipping_a_sent_year_is_refused(w):
    with pytest.raises(service.LetterError, match="not marked"):
        service.unskip_year(FY, actor=w["pres"])
    service.skip_year(FY, reason=REASON, actor=w["pres"])
    with pytest.raises(service.LetterError, match="already marked"):
        service.skip_year(FY, reason=REASON, actor=w["other"])


def test_a_letter_waiting_for_approval_stops_asking_and_is_read_only(w):
    _president(w["pres"])
    letter = _ready(w)
    service.draft(letter, tone="warm", length_words=600, notes="", use_ai=False, actor=w["pres"])
    service.send_for_approval(letter, actor=w["pres"])
    approve = f"Approve the Annual Board Letter for {FY}"
    assert approve in _titles(w["other"])
    service.skip_year(FY, reason=REASON, actor=w["other"])
    assert approve not in _titles(w["other"])
    from core import decisions

    assert not [r for r in decisions.waiting(w["other"]) if r["kind"] == "presidents_letter"]
    letter.refresh_from_db()
    for step in (
        lambda: service.decide(letter, decision="approve", actor=w["other"]),
        lambda: service.save_text(letter, title="T", body="Hello", actor=w["pres"]),
        lambda: service.refresh_facts(letter, actor=w["pres"]),
    ):
        with pytest.raises(service.LetterError, match="chose not to send"):
            step()
    # Sent after all: it carries on where it was.
    service.unskip_year(FY, actor=w["pres"])
    letter.refresh_from_db()
    assert letter.state == LetterState.BOARD_REVIEW
    assert approve in _titles(w["other"])


def test_an_approved_letter_cannot_be_signed_while_skipped(w):
    letter = _approved(w)
    sign = f"Sign the Annual Board Letter for {FY}"
    assert sign in _titles(w["pres"])
    service.skip_year(FY, reason=REASON, actor=w["other"])
    assert sign not in _titles(w["pres"])
    with pytest.raises(service.LetterError, match="chose not to send"):
        service.sign_and_publish(letter, actor=w["pres"])


def test_a_published_letter_cannot_be_skipped(w, client):
    from governance.tests.test_presidents_letter import _publish

    _publish(w, client)
    with pytest.raises(service.LetterError, match="already published"):
        service.skip_year(FY, reason=REASON, actor=w["pres"])


def test_only_the_board_may_skip(w):
    manager = make_member(roles=[Role.MANAGER])
    for user in (w["owner_a"], manager):
        with pytest.raises(PermissionDenied):
            service.skip_year(FY, reason=REASON, actor=user)
    service.skip_year(FY, reason=REASON, actor=w["pres"])
    for user in (w["owner_a"], manager):
        with pytest.raises(PermissionDenied):
            service.unskip_year(FY, actor=user)
    assert service.skip_for(FY) is not None


def test_the_choice_is_append_only_and_audited_with_ids_only(w):
    row = service.skip_year(FY, reason=REASON, actor=w["pres"])
    with pytest.raises(AppendOnlyError):
        row.reason = "changed"
        row.save()
    with pytest.raises(AppendOnlyError):
        row.delete()
    service.unskip_year(FY, actor=w["pres"])
    assert LetterSkip.objects.count() == 2
    events = AuditEvent.objects.filter(action__in=["letter.skipped", "letter.unskipped"])
    assert sorted(e.action for e in events) == ["letter.skipped", "letter.unskipped"]
    blob = json.dumps([e.metadata for e in events])
    assert "annual meeting" not in blob
    assert all(e.metadata["fiscal_year"] == FY for e in events)


def test_list_page_marks_a_year_and_sends_it_after_all(client, w):
    client.force_login(w["pres"])
    url = reverse("presidents_letters")
    page = client.get(url).content.decode()
    assert "Not sending a letter this year?" in page
    response = client.post(url, {"skip": "1", "fiscal_year": FY, "reason": ""})
    assert "Say why the letter is not being sent" in response.content.decode()
    assert not LetterSkip.objects.exists()
    response = client.post(url, {"skip": "1", "fiscal_year": FY, "reason": REASON})
    assert response.status_code == 302
    page = client.get(url).content.decode()
    assert f"No letter for {FY}" in page and REASON in page
    client.post(url, {"unskip": FY})
    assert service.skip_for(FY) is None
    assert f"No letter for {FY}" not in client.get(url).content.decode()


def test_letter_page_skips_and_sends_after_all(client, w):
    letter = service.start(FY, actor=w["pres"])
    client.force_login(w["pres"])
    page_url = reverse("presidents_letter", args=[letter.pk])
    page = client.get(page_url).content.decode()
    assert f"Not sending a letter for {FY}?" in page and "Approve the facts sheet" in page
    client.post(reverse("presidents_letter_action", args=[letter.pk, "skip"]), {"reason": REASON})
    page = client.get(page_url).content.decode()
    assert 'data-testid="letter-skipped"' in page and REASON in page
    assert "Approve the facts sheet" not in page and "Send it after all" in page
    listing = client.get(reverse("board_letters")).content.decode()
    assert "Not sending this year" in listing and REASON in listing
    client.post(reverse("presidents_letter_action", args=[letter.pk, "unskip"]))
    page = client.get(page_url).content.decode()
    assert 'data-testid="letter-skipped"' not in page and "Approve the facts sheet" in page


def test_owners_and_the_manager_cannot_skip_by_post(client, w):
    letter = service.start(FY, actor=w["pres"])
    manager = make_member(roles=[Role.MANAGER])
    for user in (w["owner_a"], manager):
        client.force_login(user)
        r1 = client.post(
            reverse("presidents_letters"), {"skip": "1", "fiscal_year": FY, "reason": REASON}
        )
        r2 = client.post(
            reverse("presidents_letter_action", args=[letter.pk, "skip"]), {"reason": REASON}
        )
        assert r1.status_code in (403, 404) and r2.status_code in (403, 404)
    assert not LetterSkip.objects.exists()
    assert PresidentsLetter.objects.unscoped("test").get().state == LetterState.FACTS


def test_a_skip_that_lands_mid_step_stops_the_step(w, monkeypatch):
    """0.116.0 review BUG-001/002: each step checks the skip again under the
    letter's row lock, so a skip recorded after the first check (a long AI
    draft, a sign-off being rendered) still stops it."""
    _president(w["pres"])
    letter = _ready(w)
    body_before = letter.body
    real = service._check_draft

    def check_then_skip(*args, **kwargs):
        notes = real(*args, **kwargs)
        service.skip_year(FY, reason=REASON, actor=w["other"])
        return notes

    monkeypatch.setattr(service, "_check_draft", check_then_skip)
    with pytest.raises(service.LetterError, match="chose not to send"):
        service.draft(
            letter, tone="warm", length_words=600, notes="", use_ai=False, actor=w["pres"]
        )
    letter.refresh_from_db()
    assert letter.body == body_before
    monkeypatch.undo()
    service.unskip_year(FY, actor=w["pres"])
    letter.refresh_from_db()
    service.draft(letter, tone="warm", length_words=600, notes="", use_ai=False, actor=w["pres"])
    service.send_for_approval(letter, actor=w["pres"])
    service.decide(letter, decision="approve", actor=w["other"])
    letter.refresh_from_db()
    real_lock = service._refuse_locked
    calls = []

    def refuse_then_skip(letter_):
        real_lock(letter_)
        if not calls:
            calls.append(1)
            service.skip_year(FY, reason=REASON, actor=w["other"])

    monkeypatch.setattr(service, "_refuse_locked", refuse_then_skip)
    with pytest.raises(service.LetterError, match="chose not to send"):
        service.sign_and_publish(letter, actor=w["pres"])
    from governance.models_letter import PublishedLetter

    assert not PublishedLetter.objects.unscoped("test").exists()


def test_a_skipped_letter_page_names_no_next_step(client, w):
    letter = service.start(FY, actor=w["pres"])
    service.skip_year(FY, reason=REASON, actor=w["pres"])
    client.force_login(w["pres"])
    page = client.get(reverse("presidents_letter", args=[letter.pk])).content.decode()
    assert 'data-testid="letter-status-skipped"' in page
    assert "check and approve the facts" not in page


def test_every_step_that_saves_rechecks_the_skip(w):
    """Aikido (0.116.0): facts, text, approval, refresh and signer edits that
    passed the first check save only after checking the skip again."""
    letter = service.start(FY, actor=w["pres"])
    LetterSkip.objects.create(fiscal_year=FY, reason=REASON, decided_by=w["pres"])
    before = letter.updated_at
    # The first check already passed (as for a step in flight): the save refuses.
    with pytest.raises(service.LetterError, match="chose not to send"):
        service._touch(letter, "state")
    letter.refresh_from_db()
    assert letter.updated_at == before


def test_a_skip_recorded_while_the_facts_are_computed_stops_the_start(w, monkeypatch):
    """Aikido (0.116.0): start checks the skip again under the year's lock."""
    from governance import letter_facts

    real = letter_facts.build

    def build_then_skip(year):
        sheet = real(year)
        service.skip_year(year, reason=REASON, actor=w["other"])
        return sheet

    monkeypatch.setattr(letter_facts, "build", build_then_skip)
    with pytest.raises(service.LetterError, match="chose not to send"):
        service.start(FY, actor=w["pres"])
    assert not PresidentsLetter.objects.unscoped("test").exists()
