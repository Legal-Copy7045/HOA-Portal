"""D-REWORK (owner 2026-12-15): the survey and vote drafts set up in one column in the order
the work is done (details, questions, documents, then open last); the documents card speaks
of a survey as a survey; the Annual Board Letter's facts sheet as one table, a fact the records
cannot give shown as a note (not sentence text in a box) and list facts shown as their lines;
the searchable picker (D-PICKER) on long multi-selects, documents newest first."""

import datetime
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from community.tests.factories import make_member
from documents import services as documents
from documents.tests.helpers import pdf
from governance import letter_facts, surveys
from governance import services as gov
from governance import vote_documents as vd

pytestmark = pytest.mark.django_db
ROOT = __import__("pathlib").Path(__file__).resolve().parents[2]


@pytest.fixture
def board():
    return make_member(board=True)


def _order(page: str, *markers: str) -> list[int]:
    return [page.index(m) for m in markers]


def test_a_draft_survey_reads_details_questions_documents_then_open(client, board):
    today = timezone.localdate()
    survey = surveys.create_survey(
        title="Pool hours",
        intro="Ask about the summer hours.",
        opens_on=today,
        closes_on=today + datetime.timedelta(days=10),
        actor=board,
    )
    surveys.add_question(survey, kind="text", prompt="Your view?", actor=board)
    client.force_login(board)
    page = client.get(reverse("survey_detail", args=[survey.pk])).content.decode()
    at = _order(page, 'id="details"', 'id="questions"', 'id="documents"', 'id="open-survey"')
    assert at == sorted(at)
    # The description has a label, in the Details card, not an unlabelled card of its own.
    details = page.split('id="details"')[1].split("</section>")[0]
    assert "<dt>Description</dt>" in details and "Ask about the summer hours." in details
    # One column: the draft is not laid out beside an empty side column.
    assert 'data-testid="survey-draft"' in page and 'class="draft-flow"' in page
    # A survey is not a vote: its documents card says so.
    docs = page.split('id="documents"')[1].split("</section>")[0]
    assert "When the survey opens" in docs and "voting" not in docs.lower()
    # Remove sits with the question's other buttons, the edit panel under the row.
    row = page.split('data-testid="survey-question"')[1].split("</li>")[0]
    assert row.index('class="actions"') < row.index("Edit this question")


def test_a_draft_vote_opens_voting_after_its_documents(client, board):
    vote = gov.create_vote(
        title="Repave the entrance",
        kind="formal",
        options=["Yes", "No"],
        closes_at=timezone.now() + datetime.timedelta(days=8),
        actor=board,
    )
    client.force_login(board)
    page = client.get(reverse("vote_detail", args=[vote.pk])).content.decode()
    if 'id="open-voting"' in page:
        assert page.index('id="documents"') < page.index('id="open-voting"')
    docs = page.split('id="documents"')[1].split("</section>")[0]
    assert "When voting opens" in docs


def test_the_documents_rows_share_one_grid(client, board):
    vote = gov.create_vote(
        title="Repave the entrance",
        kind="formal",
        options=["Yes", "No"],
        closes_at=timezone.now() + datetime.timedelta(days=8),
        actor=board,
    )
    client.force_login(board)
    page = client.get(reverse("vote_detail", args=[vote.pk])).content.decode()
    adds = page.split('data-testid="doc-add"')[1].split("</div>\n    <p")[0]
    assert adds.count('class="doc-add-row"') == 2
    css = (ROOT / "static/css/site.css").read_text()
    assert (
        ".doc-add-row { display: grid; grid-template-columns: 16rem minmax(0, 1fr) 7.5rem;" in css
    )


def test_unavailable_facts_are_notes_and_lists_are_their_lines(board):
    sheet = {
        "sections": [
            {
                "key": "finances",
                "title": "Our finances",
                "items": [
                    {"key": "income", "label": "Income", "value": "$10.00", "kind": "money"},
                    {
                        "key": "credits",
                        "label": "Credits to owners' accounts",
                        "value": letter_facts.NOT_IN_HISTORY,
                        "kind": "text",
                    },
                    {
                        "key": "work",
                        "label": "Reserve work planned",
                        "value": ["Paint the fence", "Seal the path"],
                        "kind": "list",
                    },
                ],
            }
        ]
    }
    page = render_to_string(
        "governance/_letter_facts_table.html",
        {"sheet": letter_facts.for_page(sheet), "letter": SimpleNamespace(pk=1), "edit": True},
    )
    assert 'name="v-income"' in page and 'name="drop-income"' in page
    # Not available: a note with an empty Enter it box (saved empty, the note stays), still
    # able to be left out (0.113 review BUG-001).
    assert 'data-testid="fact-unavailable"' in page
    assert '<input id="v-credits" name="v-credits" value=""' in page
    assert 'name="drop-credits"' in page
    # A list fact is its lines, never template code (0.113 found "{{ item.value|join" shown).
    assert "{{" not in page and "Paint the fence&#10;Seal the path" in page
    # One row per fact, its label tied to its box.
    assert page.count('data-testid="fact-row"') == 3
    assert '<label for="v-income">Income</label>' in page
    assert letter_facts.unavailable({"value": "Not kept in the portal"})
    assert not letter_facts.unavailable({"value": "No"})


def test_long_multi_selects_get_the_searchable_picker_documents_newest_first(client, board):
    older = documents.create_document(
        title="Older minutes", category="other", visibility="owners", file=pdf("a.pdf"), actor=board
    )
    newer = documents.create_document(
        title="Newer packet", category="other", visibility="owners", file=pdf("b.pdf"), actor=board
    )
    type(older).objects.unscoped("test: backdate").filter(pk=older.pk).update(
        created_at=timezone.now() - datetime.timedelta(days=30)
    )
    client.force_login(board)
    page = client.get(reverse("board_agenda")).content.decode()
    assert "js/multi-picker.js" in page
    select = page.split('id="add-docs"')[1].split("</select>")[0]
    assert 'data-picker-noun="document"' in select
    assert select.index("Newer packet") < select.index("Older minutes")
    assert "added " in select  # the hint: folder or kind, and the date added
    assert newer.pk


def test_the_picker_script_keeps_the_form_working_without_it():
    js = (ROOT / "static/js/multi-picker.js").read_text()
    # It enhances every select[multiple] unless opted out, keeps the original in the form,
    # never uses inline handlers or innerHTML (CSP; text only).
    assert 'querySelectorAll("select[multiple]")' in js and 'data-picker") === "off"' in js
    assert "select.hidden = true" in js
    assert "innerHTML" not in js and "onclick" not in js
    # Signed out pages do not load it.
    base = (ROOT / "templates/base.html").read_text()
    line = next(x for x in base.splitlines() if "multi-picker.js" in x)
    assert "user.is_authenticated" in line


def test_vote_documents_say_when_their_set_is_fixed(board):
    vote = gov.create_vote(
        title="Repave", kind="formal", options=["Yes", "No"],
        closes_at=timezone.now() + datetime.timedelta(days=8), actor=board,
    )  # fmt: skip
    today = timezone.localdate()
    survey = surveys.create_survey(
        title="Hours", opens_on=today, closes_on=today + datetime.timedelta(days=3), actor=board
    )
    assert vd.for_page(vote, board)["vote_documents_opens"] == "voting opens"
    assert vd.for_page(survey, board)["vote_documents_opens"] == "the survey opens"
