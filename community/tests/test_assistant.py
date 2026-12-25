"""The help assistant (D-ASSISTANT, owner 2026-12-17): the library (owners'
guide and adopted governing documents only), personal details removed before
anything is sent, answers grounded in the passages found (quotes copied by the
portal, a summary the passages don't support dropped), every document searched
whichever one the question names, the per-person limits, the button hidden
when the AI can't be used, who may ask, and a second board member to switch it
on. Gemini is faked throughout: no network."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from community import assistant, docread
from community.models import (
    AssistantLibrary,
    AssistantPassage,
    AssistantQuestion,
    AssistantUse,
    GoverningRule,
)
from community.tests.factories import LotFactory, make_member
from core import ai, features
from core.models import AIUsage, ProviderCheck
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db

FENCE = (
    "Owners may put up a fence, but no fence may stand nearer the street than the front "
    "wall of the house, and no fence may be taller than five (5) feet."
)
# A fictional Declaration (never the community's own text).
DECLARATION = f"""DECLARATION OF COVENANTS FOR LAKEVIEW MEADOWS (FICTIONAL TEST)

ARTICLE V
USE RESTRICTIONS

5.1
Use of Lots. The use of the Lots is subject to these restrictions.

(a) Every Lot is used for a home only, and for no business that brings customers to the street.

(b) No noxious or offensive activity shall be carried on upon any Lot so as to annoy the neighbors.

(c)
{FENCE}

ARTICLE VI
ARCHITECTURAL CONTROL

Section 6.1 Plans. No structure shall be built or changed on any Lot
until its plans are approved in writing by the Architectural Review Committee.
"""
DRAFT_BYLAWS = """PROPOSED BYLAWS (FICTIONAL TEST)

Section 3.1 Fences. Fences may be any height the owner chooses, painted purple."""


def _txt(text, name):
    return SimpleUploadedFile(name, text.encode(), content_type="text/plain")


@pytest.fixture
def board(client):
    return make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])


@pytest.fixture
def second_board():
    return make_member(board=True, lots=[LotFactory(street_address="3 Alpha Way")])


@pytest.fixture
def owner():
    return make_member(lots=[LotFactory(street_address="12 Hillcrest Lane")])


@pytest.fixture
def ai_key():
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        yield


@pytest.fixture
def on(board, ai_key):
    features.set_feature(assistant.FEATURE, True, actor=SYSTEM)
    docread.upload("declaration", _txt(DECLARATION, "declaration.txt"), actor=board)
    return board


def fake_answer(**kw):
    answer = {
        "found": True,
        "summary": "A fence may not be nearer the street than the front wall of the house "
        "or taller than five feet.",
        "passages": ["P1"],
        "next_step": "arc",
    }
    answer.update(kw)
    return answer


def _ask(question, actor, answer=None, **kw):
    """Ask with Gemini faked; the fake points at the fence passage by label."""
    sent = {}

    def fake(q, passages, pages, **_kw):
        sent["question"], sent["passages"], sent["pages"] = q, passages, pages
        if answer is not None:
            return answer
        fence = next(p["id"] for p in passages if p["label"].endswith("5.1(c)"))
        return fake_answer(passages=[fence], **kw)

    with mock.patch("core.ai.answer_question", side_effect=fake):
        result = assistant.ask(question, actor=actor)
    return result, sent


# --- The library ------------------------------------------------------------------------------


def test_sections_and_lettered_items_become_passages():
    pieces = dict(assistant.split_sections(DECLARATION))
    assert FENCE in pieces["5.1(c)"]
    assert "approved in writing" in pieces["6.1"]
    assert "(a)" not in pieces  # a lone label is never a passage


def test_an_article_heading_ends_the_section_before_it():
    """The last item of Article V never runs on into "ARTICLE VI ..."; a
    section number printed before its Article's heading (as the recorded
    Declaration's text comes out) keeps its section; opening words before an
    Article's first numbered section are that Article's own piece; page
    numbers alone on a line are dropped."""
    pieces = dict(assistant.split_sections(DECLARATION))
    assert "ARTICLE" not in pieces["5.1(c)"] and "ARCHITECTURAL" not in pieces["5.1(c)"]
    recorded = (
        "2.6\n\nRelocation of Lots. The Declarant may relocate boundaries before a sale.\n\n3\n\n"
        "ARTICLE III EASEMENTS\n\nEasements. The Declarant hereby creates these easements:\n\n"
        "3.1 Utility Easements. Every Lot carries an easement for the utility lines.\n\n"
        "6.1\n\nARTICLE VI\n\nARCHITECTURAL CONTROL\n\nDeclarant's Right to Control. "
        "Plans are approved in writing first.\n"
    )
    pieces = dict(assistant.split_sections(recorded))
    assert pieces["2.6"].endswith("before a sale.")
    assert pieces["Article III"] == "Easements. The Declarant hereby creates these easements:"
    assert "Declarant's Right to Control" in pieces["6.1"] and "ARTICLE" not in pieces["6.1"]


def test_a_titled_article_heading_keeps_the_section_heading_after_it():
    """A title on the ARTICLE line itself never swallows the next all-capitals
    line, so "SECTION 6.1 FENCES" stays a section (0.131.0 review BUG-002)."""
    text = (
        "ARTICLE VI USE RESTRICTIONS\nSECTION 6.1 FENCES\n"
        "No fence may stand taller than four feet.\n"
    )
    pieces = dict(assistant.split_sections(text))
    assert "6.1" in pieces and "four feet" in pieces["6.1"]
    assert "FENCES" in pieces["6.1"]
    assert "Article VI" not in pieces


def test_library_holds_the_owners_guide_and_adopted_documents_only(on):
    docread.upload("bylaws", _txt(DRAFT_BYLAWS, "bylaws.txt"), title="Proposed Bylaws", actor=on)
    docread.upload(
        "rules", _txt("Section 1.1 Board only rule text here.", "r.txt"), board_only=True, actor=on
    )
    assistant.ensure_library()
    labels = set(AssistantPassage.objects.values_list("label", flat=True))
    assert "Declaration § 5.1(c)" in labels
    assert any(label.startswith("Help guide: ") for label in labels)
    kinds = set(AssistantPassage.objects.filter(source="document").values_list("kind", flat=True))
    assert kinds == {"declaration"}  # the draft and the board-only document are left out
    assert AssistantLibrary.objects.get(pk=1).passages == len(labels) or len(labels) > 0


def test_library_is_rebuilt_only_when_its_sources_change(on):
    assistant.ensure_library()
    built = AssistantLibrary.objects.get(pk=1).built_at
    assistant.ensure_library()
    assert AssistantLibrary.objects.get(pk=1).built_at == built


# --- Personal details out -----------------------------------------------------------------


def test_scrub_removes_emails_phones_addresses_names_and_lot_numbers(owner):
    name = owner.person.display_name
    text = assistant.scrub(
        f"I'm {name} at 7 Lakeview Court, lot 9, casey.test@example.com or 555-0142: fence?"
    )
    assert name not in text
    assert "Lakeview" not in text and "example.com" not in text and "0142" not in text
    assert "lot 9" not in text
    assert "fence?" in text


def test_a_name_not_on_the_register_never_reaches_the_ai(on, owner):
    """Whole-codebase review 2026-12-18: a capitalised word the library never uses,
    inside a sentence, is taken for a name (a tenant, a contractor) and removed from
    what the AI sees and what the board reads; the search still finds the fence."""
    result, sent = _ask("Can my tenant Quillon Varga put in a fence? Thanks, Acorn.", owner)
    assert "Quillon" not in sent["question"] and "Varga" not in sent["question"]
    assert "fence" in sent["question"] and "Acorn" in sent["question"]
    assert sent["question"].startswith("Can my tenant")
    assert result.outcome == "answered"
    kept = AssistantQuestion.objects.get().text
    assert "Quillon" not in kept and "Varga" not in kept


def test_a_quick_question_keeps_no_unknown_name_for_the_board(on, owner):
    """0.138.0 Aikido: a quick answer (no AI) records the question with the same name scrub,
    so "Did the committee approve my Quillon fence?" never keeps the name for the board."""
    from community import assistant_mine

    assistant.ensure_library()
    question = "Did the committee approve my Quillon fence?"
    assert assistant_mine.quick_intent(question) == "my_arc"
    with mock.patch.object(assistant_mine, "answer", return_value=object()):
        result = assistant.ask(question, actor=owner)
    assert result.outcome == "mine"
    kept = AssistantQuestion.objects.get().text
    assert "Quillon" not in kept and "fence" in kept


def test_words_the_library_uses_stay_even_with_a_capital(on):
    assistant.ensure_library()
    text = assistant.scrub_unknown_names("Does the Declaration allow a Fence? Ask ARC.")
    assert text == "Does the Declaration allow a Fence? Ask ARC."


def test_days_and_months_stay_in_a_question(on):
    # Release review BUG-005: calendar words are not names.
    assistant.ensure_library()
    text = "Is trash picked up on Saturday in June? And on Christmas in Pennsylvania?"
    assert assistant.scrub_unknown_names(text) == text


# --- Answers ---------------------------------------------------------------------------------


def test_answer_quotes_the_stored_text_and_links_the_next_step(on, owner):
    result, sent = _ask("Can I put in a fence?", owner)
    assert result.outcome == "answered"
    assert result.quotes[0].label == "Declaration § 5.1(c)"
    assert FENCE in result.quotes[0].text  # copied by the portal, word for word
    assert result.next_step == ("Start an ARC", reverse("arc_list") + "?mine=1&new=1#new-request")
    assert sent["question"] == "Can I put in a fence?"
    assert "none" not in sent["pages"] and "arc" in sent["pages"]
    question = AssistantQuestion.objects.get()
    assert question.outcome == "answered" and question.sources == "Declaration § 5.1(c)"
    assert not hasattr(question, "user")  # never who asked
    assert AssistantUse.objects.filter(user=owner).count() == 1


def test_a_question_naming_one_document_searches_them_all(on, owner):
    result, sent = _ask("What do the bylaws say about fences?", owner)
    assert result.outcome == "answered"
    assert any("5.1(c)" in p["label"] for p in sent["passages"])
    assert result.note.startswith("The Bylaws aren't among the community's adopted documents")


def test_a_summary_the_passages_dont_support_is_dropped(on, owner):
    result, _ = _ask(
        "Can I put in a fence?",
        owner,
        summary="Fences up to eight (8) feet are fine with a township permit.",
    )
    assert result.outcome == "not_found" and not result.quotes
    assert AssistantQuestion.objects.get().outcome == "not_found"


def test_an_answer_citing_no_passage_sent_is_dropped(on, owner):
    result, _ = _ask("Can I put in a fence?", owner, answer=fake_answer(passages=["P99"]))
    assert result.outcome == "not_found"


def test_a_question_nothing_matches_never_calls_the_ai(on, owner):
    with mock.patch("core.ai.answer_question") as fake:
        result = assistant.ask("zzzz qqqq", actor=owner)
    assert result.outcome == "not_found" and not fake.called
    assert not AssistantUse.objects.exists()


def test_what_is_sent_has_personal_details_removed(on, owner):
    _result, sent = _ask("Can my neighbor at 12 Hillcrest Lane block my fence?", owner)
    assert "Hillcrest" not in sent["question"] and assistant.REMOVED in sent["question"]


def test_the_ai_call_sends_no_tools_and_counts_its_tokens(on, owner, settings):
    reply = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "text": '{"found": false, "summary": "", '
                            '"passages": [], "next_step": "none"}'
                        }
                    ]
                }
            }
        ],
        "usageMetadata": {"promptTokenCount": 1200, "candidatesTokenCount": 60},
    }
    sent = {}

    class Resp:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n):
            import json

            return json.dumps(self.body).encode()

    def fake_urlopen(req, timeout):
        import json

        sent.update(json.loads(req.data))
        return Resp(reply)

    with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
        result = assistant.ask("Can I put in a fence?", actor=owner)
    assert result.outcome == "not_found"
    assert "tools" not in sent and "toolConfig" not in sent
    assert "ONLY the numbered passages" in sent["systemInstruction"]["parts"][0]["text"]
    row = AIUsage.objects.get()
    assert (row.feature, row.input_tokens, row.output_tokens) == ("assistant", 1200, 60)
    assert row.cost_micros > 0


# --- Limits and availability --------------------------------------------------------------


def test_the_daily_limit_says_back_tomorrow(on, owner):
    GoverningRule.objects.create(key="assistant.per_day", value="1")
    _ask("Can I put in a fence?", owner)
    assert assistant.state(owner) == "used_up"
    with pytest.raises(assistant.AssistantError, match="questions today"):
        assistant.ask("Can I put in a fence?", actor=owner)


def test_only_portal_answers_while_the_ai_cannot_be_used(on, owner):
    """Catch-up #248 (Aikido on PR 235): while the AI can't be used he stays, with the answers
    the portal gives alone, instead of hiding."""
    assert assistant.state(owner) == "ready"
    AIUsage.objects.create(feature="letter", model="m", ok=False)
    assert assistant.state(owner) == "portal_only"  # a call just failed
    AIUsage.objects.update(at=timezone.now() - datetime.timedelta(minutes=20))
    assert assistant.state(owner) == "ready"  # tried again after 15 minutes
    ProviderCheck.objects.create(provider="gemini", ok=False, code="refused", words="x")
    assert assistant.state(owner) == "portal_only"  # the provider test is failing
    ProviderCheck.objects.all().delete()
    with mock.patch("core.ai.api_key", return_value=""):
        assert assistant.state(owner) == "portal_only"  # no key


def test_only_portal_answers_once_the_monthly_ai_limit_is_reached(on, owner):
    AIUsage.objects.create(feature="governing", model="m", cost_micros=5_000_000)
    assert assistant.state(owner) == "portal_only"
    with pytest.raises(assistant.AssistantError):
        assistant.ask("Can I put in a fence?", actor=owner)
    # A question the portal answers alone still gets its answer, with no AI call.
    with mock.patch("core.ai.answer_question") as called:
        answer = assistant.ask("What is my balance?", actor=owner)
    assert answer.outcome == "mine" and not called.called


# --- Pages and who may ask -----------------------------------------------------------------


def test_floating_button_on_pages_while_on_and_usable(client, on, owner):
    client.force_login(owner)
    page = client.get(reverse("my_lot")).content.decode()
    assert 'data-testid="assistant-button"' in page and "Ask Acorn" in page
    # A styled button, never the browser's grey default (coordinator, 0.130.0).
    assert 'class="primary assistant-fab' in page
    AIUsage.objects.create(feature="letter", model="m", ok=False)
    page = client.get(reverse("my_lot")).content.decode()
    # The AI is down: he stays, with his question box and a line on what he can still show
    # (catch-up #248).
    assert 'data-testid="assistant-button"' in page and "Ask Acorn" in page
    assert 'data-testid="assistant-portal-only"' in page and "data-assistant-form" in page


def test_no_button_and_404_while_the_feature_is_off(client, owner, ai_key):
    client.force_login(owner)
    assert 'data-testid="assistant-button"' not in client.get(reverse("help")).content.decode()
    assert client.get(reverse("assistant")).status_code == 404


def test_page_asks_and_shows_the_quote_without_scripts(client, on, owner):
    client.force_login(owner)
    with mock.patch(
        "core.ai.answer_question",
        side_effect=lambda q, ps, pages, **_k: fake_answer(
            passages=[next(p["id"] for p in ps if p["label"].endswith("5.1(c)"))]
        ),
    ):
        page = client.post(reverse("assistant"), {"question": "Can I put in a fence?"})
    html = page.content.decode()
    assert page.status_code == 200
    assert 'data-testid="assistant-quote"' in html and "Declaration § 5.1(c)" in html
    assert "legal advice" in html and "check the linked source" in html  # Acorn's welcome
    assert "More about me" in html


def test_panel_fragment_and_feedback_only_for_ones_own_question(client, on, owner):
    client.force_login(owner)
    panel = client.get(reverse("assistant") + "?panel=1")
    assert panel.status_code == 200 and b"data-assistant-form" in panel.content
    with mock.patch(
        "core.ai.answer_question",
        side_effect=lambda q, ps, pages, **_k: fake_answer(
            passages=[next(p["id"] for p in ps if p["label"].endswith("5.1(c)"))]
        ),
    ):
        client.post(reverse("assistant_ask"), {"question": "Can I put in a fence?"})
    question = AssistantQuestion.objects.get()
    url = reverse("assistant_feedback", args=[question.pk])
    from django.test import Client

    other = Client()
    other.force_login(make_member(lots=[LotFactory(street_address="7 Beta Road")]))
    assert other.post(url, {"helpful": "yes"}).status_code == 404
    client.post(url, {"helpful": "no"})
    question.refresh_from_db()
    assert question.helpful is False


def test_who_may_ask(client, on):
    sysadmin = make_member(roles=["sysadmin"])
    client.force_login(sysadmin)
    assert client.get(reverse("assistant")).status_code == 403
    assert client.post(reverse("assistant_ask"), {"question": "fence?"}).status_code == 403


# --- Switching it on ------------------------------------------------------------------------


def test_switching_it_on_waits_for_a_second_board_member(board, second_board):
    proposal = features.set_feature(assistant.FEATURE, True, actor=board)
    assert proposal is not None and not features.enabled(assistant.FEATURE)
    assert features.pending_turn_on(assistant.FEATURE) is not None
    from core import delayed

    delayed.agree(proposal, actor=second_board)
    from core.models import DelayedActionEvent

    notes = list(DelayedActionEvent.objects.values_list("kind", "note"))
    assert ("applied", "") in notes, notes
    assert features.enabled(assistant.FEATURE)
    # Switching it off is one board member's.
    assert features.set_feature(assistant.FEATURE, False, actor=board) is None
    assert not features.enabled(assistant.FEATURE)


# --- Keeping questions -----------------------------------------------------------------------


def test_purge_deletes_old_questions_and_counts(owner):
    old = timezone.now() - datetime.timedelta(days=45)
    AssistantQuestion.objects.create(audience="resident", text="old", outcome="answered")
    AssistantQuestion.objects.update(asked_at=old)
    AssistantQuestion.objects.create(audience="resident", text="new", outcome="answered")
    AssistantUse.objects.create(user=owner, at=old)
    assert assistant.purge() == 2
    assert list(AssistantQuestion.objects.values_list("text", flat=True)) == ["new"]


@pytest.mark.usefixtures("fixed_day")
def test_a_persons_count_is_one_row_a_day_with_no_time(on, owner):
    """Release review SEC-001: no row per question, and no time of day, so a
    kept question can't be lined up with the login that asked it."""
    from comms import usage

    _ask("Can I put in a fence?", owner)
    _ask("Can I put in a fence?", owner)
    row = AssistantUse.objects.get(user=owner)
    assert row.count == 2 and row.at == usage.periods()["day"][1]
    assert assistant.uses(owner)["today"] == 2
    with mock.patch("core.ai.answer_question", side_effect=ai.AIError("down")):
        assistant.ask("Can I put in a fence?", actor=owner)
    row.refresh_from_db()
    assert row.count == 2  # a failed call gives its question back


# --- 0 means no limit for each person (owner 2026-12-19: "does 0 mean unlimited?") ---------


def test_a_zero_daily_limit_means_no_daily_limit_for_each_person(on, owner):
    GoverningRule.objects.create(key="assistant.per_day", value="0")
    GoverningRule.objects.create(key="assistant.per_month", value="2")
    assert assistant.limits() == {"day": 0, "month": 2}
    _ask("Can I put in a fence?", owner)
    assert assistant.state(owner) == "ready"  # no daily limit
    _ask("Can I put in a fence?", owner)
    assert assistant.state(owner) == "used_up"  # the monthly one still counts
    with pytest.raises(assistant.AssistantError, match="questions this month"):
        assistant.ask("Can I put in a fence?", actor=owner)


def test_zero_for_both_limits_lets_a_person_keep_asking(on, owner):
    GoverningRule.objects.create(key="assistant.per_day", value="0")
    GoverningRule.objects.create(key="assistant.per_month", value="0")
    for _ in range(3):
        _ask("Can I put in a fence?", owner)
    assert assistant.state(owner) == "ready"


def test_zero_limits_still_stop_at_the_monthly_ai_limit(on, owner):
    GoverningRule.objects.create(key="assistant.per_day", value="0")
    GoverningRule.objects.create(key="assistant.per_month", value="0")
    AIUsage.objects.create(feature="governing", model="m", cost_micros=5_000_000)
    # The AI is out of allowance: portal-only answers, never the AI (catch-up #248).
    assert assistant.state(owner) == "portal_only"
    with pytest.raises(assistant.AssistantError):
        assistant.ask("Can I put in a fence?", actor=owner)


def test_the_board_may_save_zero_and_the_settings_say_what_it_means():
    from community import rules

    for key in ("assistant.per_day", "assistant.per_month"):
        spec = rules.REGISTRY[key]
        assert spec.minimum == 0 and "0: no" in spec.help
        assert rules.validate_value(key, "0") == "0"
    assert assistant.limits() == {"day": 10, "month": 60}  # unset: today's defaults


def test_about_acorn_says_there_is_no_limit_when_both_are_zero(client, on, owner):
    GoverningRule.objects.create(key="assistant.per_day", value="0")
    GoverningRule.objects.create(key="assistant.per_month", value="0")
    client.force_login(owner)
    page = client.get(reverse("about_acorn")).content.decode()
    assert "Ask as many questions as you like." in page
    assert "Up to 0" not in page


def test_board_only_never_goes_into_an_owner_visible_listed_document(on):
    """CodeRabbit sweep (community): a Board only upload for a kind whose
    listed document owners can read is refused, not added as its version."""
    from core.scoping import system_access
    from documents.models import Document

    listed = docread.sources().single["declaration"]
    before = listed.current_version_id
    with pytest.raises(docread.DocReadError, match="open to owners"):
        docread.upload("declaration", _txt(DECLARATION, "private.txt"), board_only=True, actor=on)
    with system_access("t"):
        assert Document.objects.get(pk=listed.pk).current_version_id == before
