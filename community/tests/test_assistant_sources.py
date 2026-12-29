"""An answer names and links its sources; the documents' own words stay behind "Read the exact
words" (D-ASSISTANT-SOURCES, owner 2026-12-28). All data is fictional."""

import re

import pytest
from django.template.loader import render_to_string
from django.urls import reverse

from community import assistant
from community.assistant_views import _answer_text
from community.tests.factories import LotFactory, make_member
from community.tests.test_assistant_context import _fake, _post, lot, on, owner  # noqa: F401

RULE = "No fence may be nearer the road than the front wall of the house."


def _q(label="Declaration § 5.1(g)", text=RULE, url="/documents/1/", **more):
    return assistant.Quote(label, text, url, **more)


def _html(*quotes, **more):
    answer = assistant.Answer("answered", summary="Ask first.", quotes=list(quotes), **more)
    return render_to_string("community/assistant/documents.html", {"answer": answer})


def _showing(html):
    """What a reader sees before opening anything."""
    return re.sub(r"<details\b.*?</details>", "", html, flags=re.S)


@pytest.mark.django_db
def test_an_answer_shows_its_source_and_not_the_documents_text(client, on, owner):  # noqa: F811
    fake, _sent = _fake()
    client.force_login(owner)
    html = _post(client, "Tell me about assessments", fake)
    answer = html.split('data-testid="assistant-lead"')[-1]
    sources = answer.split('data-testid="assistant-sources"', 1)[1]
    fold = sources.index('<details class="assistant-words" data-testid="assistant-words">')
    assert "<a href=" in sources[:fold] and "Declaration §" in sources[:fold]
    assert "<blockquote" not in _showing(html)
    assert 'data-testid="assistant-quote"' in sources[fold:]  # still there, one tap away


@pytest.mark.parametrize("source", ["document", "guide", "help", "setting", "manual", "community"])
def test_every_kind_of_source_is_folded(source):
    html = _html(_q(source=source))
    assert RULE not in _showing(html) and RULE in html
    assert "Declaration § 5.1(g)" in _showing(html) and "<details open" not in html


def test_a_source_is_named_once_and_a_manual_has_no_link():
    html = _showing(_html(_q(), _q(text="Second piece."), _q("Finance manual: Refunds", url="")))
    assert html.count("Declaration § 5.1(g)") == 1 and html.count("<li>") == 2
    assert html.count("<a href=") == 1 and "Finance manual: Refunds" in html


def test_the_scan_warning_shows_without_opening_anything():
    # Also when only the second piece of the same section came from the scan.
    assert "Read from a scan" in _showing(_html(_q(), _q(text="6 feet", read_once=True)))
    assert "Read from a scan" not in _html(_q())


@pytest.mark.django_db
def test_the_boards_exact_answer_shows_in_full():
    from community import community_guide

    board = make_member(board=True, lots=[LotFactory()])
    community_guide.save_answer(None, question="Who plows?", answer="The township.", actor=board)
    [p] = [p for p in community_guide.passages() if "Who plows?" in p["label"]]
    html = _showing(_html(_q(p["label"], p["text"], p["url"], source="community"), _q()))
    assert "The township." in html and RULE not in html
    assert html.count(p["label"]) == 1  # not listed a second time as a source


def test_an_answer_left_to_the_document_says_so():
    for line in (assistant.DOCUMENT_SAYS, assistant.MANUAL_SAYS):
        assert "best read in the" in line and "own words" in line


def test_the_conversation_for_the_board_names_the_source():
    text = _answer_text(assistant.Answer("answered", summary="Ask first.", quotes=[_q(), _q()]))
    assert text == "Ask first.\nSource: Declaration § 5.1(g)"


@pytest.mark.django_db
def test_about_the_helper_says_where_the_words_are(client, on, owner):  # noqa: F811
    client.force_login(owner)
    assert "Read the exact words" in client.get(reverse("about_acorn")).content.decode()
