"""AI usage and the monthly AI limit (D-AI-USAGE, owner 2026-12-17), and
Gemini's provider test by day (owner 2026-12-17: every 30 minutes from 7 a.m.
to 10 p.m. community time, none overnight, skipped when a real AI request
just worked, which is recorded as the test). Counts only: no text kept."""

from __future__ import annotations

import datetime
import json
from unittest import mock

import pytest
from django.utils import timezone

from community.tests.factories import make_member
from core import ai, ai_usage, provider_checks
from core.models import AIUsage, AIUsageNotice, ProviderCheck

pytestmark = pytest.mark.django_db

MODEL = "gemini-2.5-flash-lite"


def _usage(inp, out):
    return {"promptTokenCount": inp, "candidatesTokenCount": out}


def _at(hour, minute=0):
    """A moment at ``hour`` in the community's time zone, today."""
    from community import site_time

    day = timezone.localdate()
    return datetime.datetime(day.year, day.month, day.day, hour, minute, tzinfo=site_time.zone())


def test_cost_is_counted_per_model_and_unknown_models_cost_the_most():
    cheap = ai_usage.cost_micros(MODEL, 1_000_000, 0)
    unknown = ai_usage.cost_micros("some-new-model", 1_000_000, 0)
    assert 0 < cheap < unknown


def test_a_call_records_counts_only():
    row = ai_usage.record("assistant", MODEL, _usage(1200, 60))
    assert (row.feature, row.input_tokens, row.output_tokens, row.ok) == (
        "assistant",
        1200,
        60,
        True,
    )
    assert not hasattr(row, "text") and not hasattr(row, "user")
    assert ai_usage.record("made-up", MODEL, None).feature == "other"


@pytest.mark.usefixtures("fixed_day")
def test_the_board_is_told_once_at_80_and_100_percent(settings):
    make_member(board=True)
    with mock.patch.object(ai_usage, "limit_cents", return_value=1):  # $0.01
        with mock.patch.object(ai_usage, "_tell_board") as tell:
            AIUsage.objects.create(feature="letter", model=MODEL, cost_micros=8_500, ok=True)
            assert [n.percent for n in ai_usage.check()] == [80]
            assert ai_usage.check() == []  # once a month
            AIUsage.objects.create(feature="letter", model=MODEL, cost_micros=5_000, ok=True)
            assert [n.percent for n in ai_usage.check()] == [100]
        assert tell.call_count == 2
        assert not ai_usage.available()
        with pytest.raises(ai.AIError, match="allowance is used up"):
            ai_usage.guard("assistant")
    assert AIUsageNotice.objects.count() == 2


def test_a_limit_of_nothing_stops_all_ai_use():
    with mock.patch.object(ai_usage, "limit_cents", return_value=0):
        assert not ai_usage.available()


def test_usable_needs_a_key_room_a_passing_test_and_no_recent_failure():
    with mock.patch("core.ai.api_key", return_value=""):
        assert not ai_usage.usable()
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        assert ai_usage.usable()
        ProviderCheck.objects.create(provider="gemini", ok=False, code="x", words="x")
        assert not ai_usage.usable()
        ProviderCheck.objects.create(provider="gemini", ok=True, code="ok", words="ok")
        assert ai_usage.usable()
        ai_usage.record("assistant", MODEL, None, ok=False)
        assert not ai_usage.usable()  # a failed call: hidden for 15 minutes
        later = timezone.now() + datetime.timedelta(minutes=ai_usage.RETRY_MINUTES + 1)
        assert ai_usage.usable(later)


def test_gemini_is_tested_only_by_day_and_not_twice_in_30_minutes():
    assert not provider_checks._gemini_due(None, _at(6, 59))
    assert not provider_checks._gemini_due(None, _at(22, 0))
    assert provider_checks._gemini_due(None, _at(7, 0))
    recent = ProviderCheck(provider="gemini", ok=True, at=_at(12, 0))
    assert not provider_checks._gemini_due(recent, _at(12, 20))
    assert provider_checks._gemini_due(recent, _at(12, 30))


def test_a_real_request_counts_as_the_test_and_skips_the_next_one():
    now = timezone.now()
    ai_usage.record("assistant", MODEL, _usage(500, 20))
    check = ProviderCheck.objects.get(provider="gemini")
    assert (check.ok, check.code) == (True, "in_use")
    assert not provider_checks._gemini_due(None, now)  # an AI request just worked
    ai_usage.record("assistant", MODEL, _usage(500, 20))
    assert ProviderCheck.objects.filter(provider="gemini").count() == 1  # not again so soon


def test_the_hourly_run_leaves_gemini_to_its_own_task_unless_forced():
    gemini = next(p for p in provider_checks.PROVIDERS if p.key == "gemini")
    assert gemini.own_task
    ran = []
    fake = provider_checks.Provider(
        **{
            **gemini.__dict__,
            "run": lambda: ran.append(1) or provider_checks.ok("ok"),
            "configured": lambda: True,
        }
    )
    with mock.patch.object(provider_checks, "PROVIDERS", (fake,)):
        provider_checks.run_all(now=_at(12))
        assert ran == []
        provider_checks.run_all(now=_at(12), only="gemini")
        assert ran == [1]
        provider_checks.run_all(now=_at(23), force=True)
        assert ran == [1, 1]  # Test providers now: every provider, any hour


# --- Aikido 2026-12-17 (PR 211): calls reserve their likely cost first --------------------


def test_a_call_that_would_pass_the_limit_is_refused_before_it_is_sent():
    with mock.patch.object(ai_usage, "limit_cents", return_value=1):  # $0.01 = 10,000 micros
        held = ai_usage.reserve("assistant", MODEL, 6_000)
        with pytest.raises(ai.AIError):
            ai_usage.reserve("letter", MODEL, 6_000)  # the first call holds its share
        ai_usage.record("assistant", MODEL, _usage(1000, 10), held=held)
        row = AIUsage.objects.get(pk=held.pk)
        assert row.input_tokens == 1000 and row.cost_micros < 6_000
        assert AIUsage.objects.count() == 1  # corrected in place, not a second row
        assert ai_usage.reserve("letter", MODEL, 6_000)  # the room came back


def test_a_failed_call_gives_its_reservation_back():
    with mock.patch.object(ai_usage, "limit_cents", return_value=1):
        held = ai_usage.reserve("assistant", MODEL, 9_000)
        ai_usage.record("assistant", MODEL, None, ok=False, held=held)
        row = AIUsage.objects.get(pk=held.pk)
        assert (row.ok, row.cost_micros) == (False, 0)


def test_every_gemini_request_reserves_before_it_is_sent():
    calls = []

    def fake_open(req, timeout):
        calls.append(AIUsage.objects.count())  # the reservation exists before sending
        raise ai.urllib.error.URLError("offline")

    with (
        mock.patch.object(ai, "api_key", return_value="TESTONLY-gemini"),
        mock.patch.object(ai.urllib.request, "urlopen", side_effect=fake_open),
        pytest.raises(ai.AIError),
    ):
        ai.answer_question("How tall can a fence be?", [], [])
    assert calls == [1]
    assert AIUsage.objects.get().ok is False


def test_no_gemini_test_once_the_allowance_is_used_up():
    with mock.patch.object(ai_usage, "limit_cents", return_value=0):
        assert not provider_checks._gemini_due(None, _at(12))
    assert provider_checks._gemini_due(None, _at(12))


def test_a_file_sent_inline_is_reserved_by_the_page_not_by_its_bytes():
    """Release review BUG-002: a 10 MB scan is billed by page, not by byte."""
    body = {
        "contents": [
            {"parts": [{"text": "Read this"}, {"inline_data": {"data": "A" * 10_000_000}}]}
        ]
    }
    size, files = ai_usage.request_size(body)
    assert files == 1 and size < 1_000
    estimate = ai_usage.estimate_micros(MODEL, size, 8192, files)
    assert estimate * 10 < ai_usage.estimate_micros(MODEL, 10_000_000, 8192)


def test_any_failure_after_sending_settles_the_reservation_at_its_estimate():
    """Release review BUG-003 and EXP-005: a reset connection is recorded as
    failed, and a call lost after it was sent keeps its estimate."""
    with (
        mock.patch.object(ai, "api_key", return_value="TESTONLY-gemini"),
        mock.patch.object(ai.urllib.request, "urlopen", side_effect=ConnectionResetError()),
        pytest.raises(ai.AIError),
    ):
        ai.answer_question("How tall can a fence be?", [], [])
    row = AIUsage.objects.get()
    assert row.ok is False and row.cost_micros > 0


def test_a_long_pdf_reserves_every_page_and_every_reader_sends_its_output_cap():
    """Aikido PR 213: a 150-page PDF reserves 150 pages, and a reader with no
    cap of its own sends one, so the reservation covers the whole call."""
    import base64
    import io

    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(150):
        writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    data = base64.b64encode(buf.getvalue()).decode()
    body = {
        "contents": [{"parts": [{"inline_data": {"mime_type": "application/pdf", "data": data}}]}]
    }
    assert ai_usage.request_size(body)[1] == 150
    sent = {}

    def fake_open(req, timeout):
        sent["body"] = ai.json.loads(req.data)
        raise ai.urllib.error.URLError("offline")

    with (
        mock.patch.object(ai, "api_key", return_value="TESTONLY-gemini"),
        mock.patch.object(ai.urllib.request, "urlopen", side_effect=fake_open),
        pytest.raises(ai.AIError),
    ):
        ai._generate_json([{"text": "x"}], {"type": "object"}, timeout=5, feature="governing")
    assert sent["body"]["generationConfig"]["maxOutputTokens"] == ai.READER_MAX_OUTPUT
    # Too little room left for the whole call: refused before anything is sent.
    with (
        mock.patch.object(ai_usage, "limit_cents", return_value=1),
        mock.patch.object(ai, "api_key", return_value="TESTONLY-gemini"),
        mock.patch.object(ai.urllib.request, "urlopen") as never,
        pytest.raises(ai.AIError),
    ):
        ai._generate_json(
            [{"inline_data": {"mime_type": "application/pdf", "data": data}}],
            {"type": "object"},
            timeout=5,
            feature="governing",
        )
    never.assert_not_called()


# --- Why a call failed (owner 2026-12-18: "is there any logging?") -------------------------


class _Reply:
    def __init__(self, payload):
        self.body = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n):
        return self.body


def _answer(payload=None, error=None):
    sent = []

    def fake_open(req, timeout):
        sent.append(json.loads(req.data))
        if error is not None:
            raise error
        return _Reply(payload)

    with (
        mock.patch.object(ai, "api_key", return_value="TESTONLY-gemini"),
        mock.patch.object(ai.urllib.request, "urlopen", side_effect=fake_open),
        pytest.raises(ai.AIError),
    ):
        ai.answer_question("How tall can a fence be?", [], [])
    return sent, AIUsage.objects.get()


def test_an_answer_cut_off_by_its_length_limit_is_a_failure_with_its_reason():
    thinking_only = {
        "candidates": [{"content": {"role": "model"}, "finishReason": "MAX_TOKENS"}],
        "usageMetadata": {"promptTokenCount": 900, "thoughtsTokenCount": 4096},
    }
    sent, row = _answer(thinking_only)
    assert (row.ok, row.reason, row.output_tokens) == (False, "too_long", 4096)
    # One question's own failure never hides the button from everyone (0.131.0 review).
    assert not ai_usage.recently_failed()
    # The assistant leaves room for thinking (600 ran out in 0.130.0).
    assert sent[0]["generationConfig"]["maxOutputTokens"] == ai.ASSISTANT_MAX_OUTPUT >= 4096


def test_a_refused_request_keeps_its_status_as_the_reason():
    error = ai.urllib.error.HTTPError("https://example.invalid", 429, "quota", {}, None)
    _sent, row = _answer(error=error)
    assert (row.ok, row.reason) == (False, "http_429")


def test_a_blocked_answer_says_so():
    _sent, row = _answer({"candidates": [{"finishReason": "SAFETY"}]})
    assert row.reason == "blocked"
    assert not ai_usage.recently_failed()  # an asker can't hide Acorn for everyone


def test_a_content_failure_does_not_hide_an_earlier_service_failure():
    AIUsage.objects.create(feature="assistant", model=MODEL, ok=False, reason="http_401")
    AIUsage.objects.create(feature="assistant", model=MODEL, ok=False, reason="blocked")
    assert ai_usage.recently_failed()


def test_an_odd_answer_shape_is_a_bad_reply_not_a_crash():
    assert ai._unreadable({"candidates": {"x": 1}}) == "bad_reply"


def test_system_status_says_when_and_why_the_last_call_failed(client):
    from django.urls import reverse

    AIUsage.objects.create(feature="assistant", model=MODEL, ok=False, reason="too_long")
    from community.models import Role

    sysadmin = make_member(roles=[Role.SYSADMIN])
    client.force_login(sysadmin)
    page = client.get(reverse("system_status")).content.decode()
    assert 'data-testid="ai-last-failure"' in page
    assert "Help assistant: the answer ran past its length limit" in page
    assert "1 failed in the last 24 hours" in page


# --- Busy replies (owner 2026-12-18: Google showed a 503) ---------------------------------


def _busy():
    return ai.urllib.error.HTTPError("https://example.invalid", 503, "busy", {}, None)


def _ok_payload():
    return {
        "candidates": [
            {
                "content": {"parts": [{"text": json.dumps({"found": False})}]},
                "finishReason": "STOP",
            }
        ],
        "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 5},
    }


def _ask_with(replies, model="gemini-flash-lite-latest"):
    urls = []

    def fake_open(req, timeout):
        urls.append(req.full_url)
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return _Reply(reply)

    with (
        mock.patch.object(ai, "api_key", return_value="TESTONLY-gemini"),
        mock.patch.object(ai, "current_model", return_value=model),
        mock.patch.object(ai.urllib.request, "urlopen", side_effect=fake_open),
        mock.patch.object(ai, "_sleep") as slept,
    ):
        try:
            result = ai.answer_question("How tall can a fence be?", [], [])
        except ai.AIError:
            result = None
    return result, urls, [c.args[0] for c in slept.call_args_list]


def test_a_busy_model_is_tried_again_and_the_answer_counts_once():
    result, urls, waits = _ask_with([_busy(), _busy(), _ok_payload()])
    assert result == {"found": False} and len(urls) == 3
    assert sum(waits) < 10
    row = AIUsage.objects.get()
    assert row.ok and row.input_tokens == 50


def test_a_latest_alias_that_stays_busy_falls_back_to_the_pinned_model():
    result, urls, _waits = _ask_with([_busy(), _busy(), _busy(), _ok_payload()])
    assert result == {"found": False}
    assert "models/gemini-3.1-flash-lite:" in urls[-1] and "latest" in urls[0]
    assert AIUsage.objects.get().model == "gemini-3.1-flash-lite"


def test_a_latest_alias_falls_back_to_3_1_then_2_5_in_that_order():
    """Owner 2026-12-18: the configured model, then 3.1 Flash-Lite, then 2.5
    Flash-Lite, each only when the one before is busy."""
    assert ai.BUSY_FALLBACK_MODELS == ("gemini-3.1-flash-lite", "gemini-2.5-flash-lite")
    result, urls, _waits = _ask_with([_busy()] * 4 + [_ok_payload()])
    assert result == {"found": False} and len(urls) == 5
    assert all("latest" in u for u in urls[:3])
    assert "models/gemini-3.1-flash-lite:" in urls[3]
    assert "models/gemini-2.5-flash-lite:" in urls[4]
    row = AIUsage.objects.get()
    assert row.ok and row.model == "gemini-2.5-flash-lite"  # the usage row names the fallback


def test_a_latest_alias_busy_on_every_model_stops_after_2_5():
    result, urls, _waits = _ask_with([_busy()] * 5)
    assert result is None and len(urls) == 5
    assert "models/gemini-2.5-flash-lite:" in urls[-1]
    row = AIUsage.objects.get()
    assert (row.ok, row.reason) == (False, "http_503")


def test_a_latest_alias_whose_fallback_refuses_does_not_go_on_to_2_5():
    """Only busy replies move down the chain: a refusal (here 404) stops it."""
    refused = ai.urllib.error.HTTPError("https://example.invalid", 404, "gone", {}, None)
    result, urls, _waits = _ask_with([_busy()] * 3 + [refused, _ok_payload()])
    assert result is None and len(urls) == 4
    assert "models/gemini-3.1-flash-lite:" in urls[-1]


def test_a_latest_alias_that_answers_first_time_uses_no_fallback():
    result, urls, _waits = _ask_with([_ok_payload()])
    assert result == {"found": False} and len(urls) == 1
    assert AIUsage.objects.get().model == "gemini-flash-lite-latest"


def test_a_price_for_each_flash_lite_in_the_chain():
    """Paid prices per million tokens (input, output), checked 2026-12-18."""
    assert ai_usage.price("gemini-3.1-flash-lite") == (0.25, 1.50)
    assert ai_usage.price("gemini-2.5-flash-lite") == (0.10, 0.40)
    assert ai_usage.price("gemini-flash-lite-latest") == (0.30, 2.50)
    assert ai_usage.price("gemini-3.5-flash-lite") == (0.30, 2.50)
    parts = [part for part, _value in ai_usage.PRICES]
    assert parts.index("3.1-flash-lite") < parts.index("flash-lite")
    assert ai_usage.cost_micros("gemini-3.1-flash-lite", 1_000_000, 1_000_000) == 1_750_000


def test_a_failure_after_the_fallback_is_recorded_under_the_fallback_model():
    """0.131.0 review EXP-004: the row names the model that failed last."""
    last = ai.BUSY_FALLBACK_MODELS[-1]
    result, urls, _waits = _ask_with([_busy()] * 4 + [TimeoutError("timed out")])
    assert result is None and last in urls[-1]
    row = AIUsage.objects.get()
    assert (row.model, row.ok, row.reason) == (last, False, "timeout")
    # A timeout on the first fallback stops there, recorded under that model.
    AIUsage.objects.all().delete()
    first = ai.BUSY_FALLBACK_MODELS[0]
    result, urls, _waits = _ask_with([_busy()] * 3 + [TimeoutError("timed out")])
    assert result is None and first in urls[-1] and len(urls) == 4
    assert AIUsage.objects.get().model == first


def test_a_busy_fallback_is_recorded_under_the_fallback_model():
    result, urls, _waits = _ask_with([_busy()] * 5)
    assert result is None and len(urls) == 5
    row = AIUsage.objects.get()
    assert (row.model, row.reason) == (ai.BUSY_FALLBACK_MODELS[-1], "http_503")


def test_still_busy_after_every_try_is_recorded_and_hides_the_button_briefly():
    result, urls, _waits = _ask_with([_busy()] * 3, model="gemini-2.5-flash-lite")
    assert result is None and len(urls) == 3  # a pinned model: no fallback
    row = AIUsage.objects.get()
    assert (row.ok, row.reason) == (False, "http_503")
    assert ai_usage.recently_failed()
    later = timezone.now() + datetime.timedelta(minutes=ai_usage.BLIP_MINUTES + 1)
    assert not ai_usage.recently_failed(later)


def test_the_tries_together_stop_near_one_tries_timeout():
    """Aikido PR 219: a model that stays busy slowly can't hold the page for minutes."""
    now = [0.0]
    timeouts = []

    def slow_busy(req, timeout):
        timeouts.append(timeout)
        now[0] += timeout  # each try uses all its time, then says busy
        raise _busy()

    with (
        mock.patch.object(ai, "api_key", return_value="TESTONLY-gemini"),
        mock.patch.object(ai, "current_model", return_value="gemini-flash-lite-latest"),
        mock.patch.object(ai.urllib.request, "urlopen", side_effect=slow_busy),
        mock.patch.object(ai, "_sleep", side_effect=lambda s: now.__setitem__(0, now[0] + s)),
        mock.patch.object(ai, "_clock", side_effect=lambda: now[0]),
        pytest.raises(ai.AIError),
    ):
        ai.answer_question("How tall can a fence be?", [], [])
    limit = timeouts[0]
    assert now[0] <= limit + ai.RETRY_SLACK and len(timeouts) < 4


def test_a_refused_key_is_not_retried():
    error = ai.urllib.error.HTTPError("https://example.invalid", 403, "no", {}, None)
    result, urls, _waits = _ask_with([error])
    assert result is None and len(urls) == 1
    assert AIUsage.objects.get().reason == "http_403"


def test_a_letter_draft_is_tried_again_when_the_ai_is_busy():
    """Aikido PR 217: letter drafting goes through the same busy retries."""
    calls = []

    def fake_open(req, timeout=None):
        calls.append(req)
        if len(calls) == 1:
            raise ai.urllib.error.HTTPError("https://example.invalid", 503, "busy", {}, None)
        return _Reply({"candidates": [{"content": {"parts": [{"text": "Dear neighbors"}]}}]})

    with (
        mock.patch.object(ai, "api_key", return_value="TESTONLY-gemini"),
        mock.patch.object(ai.urllib.request, "urlopen", side_effect=fake_open),
        mock.patch.object(ai, "_sleep"),
    ):
        text = ai.write_letter("A short letter.", "{}")
    assert len(calls) == 2 and "Dear neighbors" in text


def test_an_empty_letter_draft_is_recorded_as_a_failure_with_its_reason():
    """Aikido PR 217: an empty or odd draft is a failed call, not a success."""
    with (
        mock.patch.object(ai, "api_key", return_value="TESTONLY-gemini"),
        mock.patch.object(
            ai.urllib.request,
            "urlopen",
            return_value=_Reply({"candidates": [{"finishReason": "SAFETY"}]}),
        ),
        pytest.raises(ai.AIError),
    ):
        ai.write_letter("A short letter.", "{}")
    row = AIUsage.objects.get()
    assert (row.ok, row.reason) == (False, "blocked")
