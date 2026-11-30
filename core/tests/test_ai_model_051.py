"""The AI default model (owner, 2026-11-29) and plain refusals."""

from __future__ import annotations

from core import ai


def test_the_default_model_is_the_owners_choice(settings):
    assert ai.DEFAULT_MODEL == "gemini-flash-lite-latest"
    assert settings.GEMINI_MODEL in ("gemini-flash-lite-latest", "")  # env may override in tests


def test_a_404_names_the_model_and_where_to_change_it():
    words = ai._refusal("writing", 404, "gemini-old")
    assert "gemini-old" in words and "Keys and connections" in words and "HTTP" not in words


def test_other_refusals_stay_plain():
    assert "refused the key" in ai._refusal("reading", 403, "m")
    assert "busy" in ai._refusal("writing", 429, "m")
    assert "HTTP 500" in ai._refusal("writing", 500, "m")
