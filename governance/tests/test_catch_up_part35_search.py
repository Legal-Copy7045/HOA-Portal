"""Searching resolutions by the citation as it is shown (D-SWEEP-0179-3)."""

from __future__ import annotations

import pytest
from django.utils import timezone

from community.pa_law import CONSENT_NOTE
from community.tests.factories import make_member
from governance import search
from governance.models import Resolution

pytestmark = pytest.mark.django_db


def test_a_resolution_is_found_by_the_citation_the_page_shows():
    """An older citation holds a reminder in the middle that no page shows."""
    officer = make_member(board=True)
    Resolution.objects.create(
        number="2026-7",
        title="Fictional paint order",
        text="Paint the sign.",
        citation=f"15 Pa.C.S. § 5727 ({CONSENT_NOTE}; check with counsel), unanimous",
        adopted_on=timezone.localdate(),
        kind="resolution",
        recorded_by=officer,
    )
    found = [r.title for r in search.resolutions(officer, f"{CONSENT_NOTE}, unanimous")]
    assert found == ["2026-7 Fictional paint order"]
    assert search.resolutions(officer, "check with counsel") == []
