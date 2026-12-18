"""Acorn after the sign-in ends (catch-up 2026-12-18, EXP-002): a question sent
from a page left open past the sign-in used to show nothing (the redirect to the
sign-in page was read as an answer). The panel now says the sign-in ended and
offers to reload the page, and a feedback press is ignored the same way."""

from __future__ import annotations

from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse

from community import assistant
from community.tests.factories import LotFactory, make_member
from core import features
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db

ROOT = Path(settings.BASE_DIR)
JS = (ROOT / "static/js/assistant.js").read_text()
PANEL = (ROOT / "templates/community/assistant/panel_body.html").read_text()


def test_a_redirect_or_refusal_is_read_as_signed_out_not_as_an_answer():
    assert "if (r.redirected || r.status === 401 || r.status === 403) return SIGNED_OUT;" in JS
    assert "if (html === SIGNED_OUT) {" in JS
    assert "if (html && html !== SIGNED_OUT) put(fb, html, false);" in JS


def test_the_panel_carries_the_signed_out_line_with_a_reload_link():
    assert "<template data-assistant-signed-out>" in PANEL
    assert 'data-testid="assistant-signed-out"' in PANEL
    assert "Your sign-in has ended" in PANEL
    assert "data-assistant-reload" in PANEL
    # The reload link points back at this page, set by the script (no inline handler).
    assert "data-assistant-reload" in JS and "onclick" not in PANEL


def test_the_served_panel_carries_the_signed_out_line(client):
    owner = make_member(lots=[LotFactory()])
    features.set_feature(assistant.FEATURE, True, actor=SYSTEM)
    client.force_login(owner)
    panel = client.get(reverse("assistant") + "?panel=1").content.decode()
    assert "data-assistant-signed-out" in panel and "Reload the page" in panel
