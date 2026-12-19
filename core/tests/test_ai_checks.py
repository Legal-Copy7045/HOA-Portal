"""D-AI-CHECKS (owner 2026-12-18: "I think they could be settings on the AI tool, so they can be
tuned without a release each time"): the board's Help assistant settings say how often Gemini is
checked, in which hours, how often while it is down, and how long a failure hides Ask Acorn. The
check counts the busy fallback models, so it fails only when every one of them is down."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest

from community import rules, setup
from community.tests.factories import make_member
from core import ai, ai_usage, provider_checks, rule_guard
from core.models import AIUsage, ProviderCheck

pytestmark = pytest.mark.django_db

MODEL = "gemini-flash-lite-latest"
KEYS = ("ai.check_minutes", "ai.check_hours", "ai.recheck_minutes", "ai.hide_minutes")


def _at(hour, minute=0, second=0):
    """A moment at ``hour`` in the community's time zone on a fixed day."""
    from community import site_time

    return datetime.datetime(2026, 12, 10, hour, minute, second, tzinfo=site_time.zone())


def _settings(**values):
    """Patch the board's settings: keys without "ai." (check_minutes=60, ...)."""
    real = rules.rule

    def fake(key):
        short = key.removeprefix("ai.")
        return values[short] if key.startswith("ai.") and short in values else real(key)

    return mock.patch("community.rules.rule", side_effect=fake)


def _check(at, ok=True):
    return ProviderCheck.objects.create(provider="gemini", ok=ok, code="x", words="x", at=at)


def _call(at, ok=False, reason="http_503"):
    return AIUsage.objects.create(
        feature="assistant", model=MODEL, ok=ok, reason="" if ok else reason, at=at
    )


# --- the settings ---------------------------------------------------------------------------


def test_the_four_settings_are_in_the_help_assistant_settings_with_the_new_defaults():
    specs = {k: rules.REGISTRY[k] for k in KEYS}
    assert {s.group for s in specs.values()} == {"Help assistant"}
    assert [specs[k].default for k in KEYS] == ["15", "all", "2", "15"]
    assert dict(specs["ai.check_hours"].choices)["all"] == "Around the clock"
    assert specs["ai.check_minutes"].minimum == 5  # never a request a minute
    step = next(s for s in setup.STEPS if "Help assistant" in s.groups)
    assert set(KEYS) <= {r.key for r in setup.rules_for(step.key)}  # in the setup wizard
    # Operational timings, not control thresholds (no second board member to change them).
    assert {"ai.check_minutes", "ai.recheck_minutes", "ai.hide_minutes"} <= rule_guard.NOT_CONTROLS


def test_the_defaults_check_every_15_minutes_around_the_clock_and_every_2_while_down():
    assert ai_usage.check_minutes() == 15
    assert ai_usage.recheck_minutes() == 2
    assert ai_usage.hide_minutes() == 15
    assert ai_usage.check_hours() == (0, 24)


def test_a_board_member_tunes_them_without_a_release():
    board = make_member(board=True)
    from community import services

    services.set_rule(key="ai.check_minutes", value="60", actor=board)
    services.set_rule(key="ai.check_hours", value="7-22", actor=board)
    services.set_rule(key="ai.recheck_minutes", value="5", actor=board)
    services.set_rule(key="ai.hide_minutes", value="30", actor=board)
    assert ai_usage.check_minutes() == 60
    assert ai_usage.check_hours() == (7, 22)
    assert ai_usage.recheck_minutes() == 5
    assert ai_usage.hide_minutes() == 30


def test_odd_stored_values_fall_back_safely():
    with _settings(check_hours="25-3", check_minutes="0", recheck_minutes="x"):
        assert ai_usage.check_hours() == (0, 24)
        assert ai_usage.check_minutes() == 5  # the floor
        assert ai_usage.recheck_minutes() == ai_usage.RECHECK_MINUTES


# --- when a check is due --------------------------------------------------------------------


def test_by_default_gemini_is_checked_at_night_too_every_15_minutes():
    assert provider_checks._gemini_due(None, _at(3, 0))
    assert provider_checks._gemini_due(None, _at(23, 30))
    newest = _check(_at(3, 0))
    assert not provider_checks._gemini_due(newest, _at(3, 10))
    assert provider_checks._gemini_due(newest, _at(3, 15))
    # The task runs on the minute: a few seconds early still counts.
    assert provider_checks._gemini_due(newest, _at(3, 14, 50))


def test_the_board_can_limit_the_hours_and_the_rate():
    with _settings(check_hours="7-22", check_minutes="60"):
        assert not provider_checks._gemini_due(None, _at(6, 59))
        assert provider_checks._gemini_due(None, _at(7, 0))
        assert not provider_checks._gemini_due(None, _at(22, 0))
        newest = _check(_at(12, 0))
        assert not provider_checks._gemini_due(newest, _at(12, 45))
        assert provider_checks._gemini_due(newest, _at(13, 0))


def test_a_real_request_that_worked_skips_the_check():
    _call(_at(12, 5), ok=True)
    assert not provider_checks._gemini_due(None, _at(12, 10))
    assert provider_checks._gemini_due(None, _at(12, 21))


def test_after_a_failed_check_it_is_checked_every_2_minutes_until_it_answers():
    failed = _check(_at(12, 0), ok=False)
    assert not provider_checks._gemini_due(failed, _at(12, 1))
    assert provider_checks._gemini_due(failed, _at(12, 2))
    with _settings(recheck_minutes="5"):
        assert not provider_checks._gemini_due(failed, _at(12, 4))
        assert provider_checks._gemini_due(failed, _at(12, 5))
    passed = _check(_at(12, 2))
    assert not provider_checks._gemini_due(passed, _at(12, 4))  # back to every 15


def test_a_failed_real_question_brings_the_next_check_forward():
    newest = _check(_at(12, 0))
    _call(_at(12, 3), ok=False, reason="http_503")
    assert provider_checks._gemini_due(newest, _at(12, 4))


def test_a_content_failure_says_nothing_about_the_service():
    newest = _check(_at(12, 0))
    _call(_at(12, 3), ok=False, reason="blocked")
    assert not provider_checks._gemini_due(newest, _at(12, 4))


def test_no_check_once_the_allowance_is_used_up_even_while_down():
    failed = _check(_at(12, 0), ok=False)
    with mock.patch.object(ai_usage, "limit_cents", return_value=0):
        assert not provider_checks._gemini_due(failed, _at(12, 10))


def test_the_task_tests_only_gemini_and_the_settings_decide():
    from core import tasks

    with mock.patch.object(provider_checks, "run_all", return_value=[]) as ran:
        tasks.gemini_check(0)
    ran.assert_called_once_with(only="gemini")


# --- hiding and bringing Acorn back ---------------------------------------------------------


def test_a_passing_check_after_a_failed_question_brings_acorn_straight_back():
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        ai_usage.record("assistant", MODEL, None, ok=False, reason="http_401")
        assert not ai_usage.usable()
        ProviderCheck.objects.create(provider="gemini", ok=True, code="ok", words="ok")
        assert ai_usage.usable()


def test_the_board_sets_how_long_a_failure_hides_acorn():
    from django.utils import timezone

    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        row = ai_usage.record("assistant", MODEL, None, ok=False, reason="http_401")
        later = row.at + datetime.timedelta(minutes=10)
        assert not ai_usage.usable(later)
        with _settings(hide_minutes="5"):
            assert ai_usage.usable(later)
        failed = ProviderCheck.objects.create(provider="gemini", ok=False, code="x", words="x")
        AIUsage.objects.all().delete()
        assert not ai_usage.usable()
        with _settings(hide_minutes="1"):
            ProviderCheck.objects.filter(pk=failed.pk).update(
                at=timezone.now() - datetime.timedelta(minutes=2)
            )
            assert ai_usage.usable()


def test_a_real_request_that_works_while_down_records_a_passing_check():
    _check(_at(12, 0), ok=False)
    provider_checks.ai_request_worked(now=_at(12, 1))
    newest = ProviderCheck.objects.order_by("-at", "-id").first()
    assert (newest.ok, newest.code) == (True, "in_use")


# --- the check counts the fallback models ---------------------------------------------------


def _pings(answers):
    """ai.ping replaced: ``answers`` maps a model to None (answers) or an HTTP status."""
    tried = []

    def ping(model=""):
        tried.append(model)
        status = answers[model]
        if status:
            raise ai.AIError("busy", status)

    return tried, mock.patch.object(ai, "ping", side_effect=ping)


def test_the_check_passes_when_the_model_in_use_answers():
    tried, patched = _pings({MODEL: None})
    with mock.patch.object(ai, "current_model", return_value=MODEL), patched:
        outcome = provider_checks._gemini()
    assert outcome.ok and tried == [MODEL]


def test_a_busy_model_whose_fallback_answers_keeps_acorn_available():
    fallbacks = ai.busy_fallbacks(MODEL)
    assert fallbacks and MODEL not in fallbacks
    tried, patched = _pings({MODEL: 503, **dict.fromkeys(fallbacks)})
    with mock.patch.object(ai, "current_model", return_value=MODEL), patched:
        outcome = provider_checks._gemini()
    assert outcome.ok and tried == [MODEL, fallbacks[0]]
    assert fallbacks[0] in outcome.words


def test_the_check_fails_only_when_every_model_is_busy():
    fallbacks = ai.busy_fallbacks(MODEL)
    tried, patched = _pings({MODEL: 503, **dict.fromkeys(fallbacks, 429)})
    with mock.patch.object(ai, "current_model", return_value=MODEL), patched:
        outcome = provider_checks._gemini()
    assert not outcome.ok and outcome.code == "busy"
    assert tried == [MODEL, *fallbacks]


def test_a_refused_key_or_unknown_model_does_not_try_the_fallbacks():
    for status in (401, 403, 404):
        tried, patched = _pings({MODEL: status})
        with mock.patch.object(ai, "current_model", return_value=MODEL), patched:
            outcome = provider_checks._gemini()
        assert not outcome.ok and outcome.code == "refused" and tried == [MODEL]


def test_a_pinned_model_has_no_fallbacks_like_a_real_request():
    assert ai.busy_fallbacks("gemini-2.5-flash-lite") == []
    tried, patched = _pings({"gemini-2.5-flash-lite": 503})
    with mock.patch.object(ai, "current_model", return_value="gemini-2.5-flash-lite"), patched:
        assert not provider_checks._gemini().ok
    assert tried == ["gemini-2.5-flash-lite"]


def test_the_provider_test_uses_the_fallback_aware_check():
    gemini = provider_checks.BY_KEY["gemini"]
    assert gemini.run is provider_checks._gemini and gemini.own_task
