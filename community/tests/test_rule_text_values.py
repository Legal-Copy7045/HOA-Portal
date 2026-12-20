"""Free-text rules (B084 persona suite finding): only the covenants' word
for the charge (``charge.term``) is limited to one or two plain words; the
board offices' duties (D158, "a sentence or two, with the article") and the
tax lists (account numbers, 1099 codes) are plain text that fits the stored
value. Before the fix every free-text rule was refused unless it was one or
two words, so no board could record an office's duties."""

import pytest

from community import services
from community.rules import (
    LOCATION_RULES,
    LOT_NUMBER_RULES,
    REGISTRY,
    TERM_RULES,
    TEXT,
    TEXT_MAX,
    validate_value,
)
from community.tests.factories import make_member

pytestmark = pytest.mark.django_db


def test_the_charge_term_is_still_one_or_two_words():
    assert validate_value("charge.term", "Levy / Levies") == "Levy / Levies"
    with pytest.raises(ValueError, match="one or two plain words"):
        validate_value("charge.term", "Monthly assessment 2027")


def test_office_duties_take_a_sentence_with_the_article():
    text = "Keeps the minutes and the seal; signs certificates. Bylaws Art. V, Sec. 4."
    assert validate_value("office.secretary_duties", text) == text


def test_the_tax_lists_take_numbers():
    assert validate_value("tax.nonqualifying_accounts", "4100 4150, 42") == "4100 4150, 42"


@pytest.mark.parametrize("bad", ["x" * (TEXT_MAX + 1), "two\nlines", "tab\there"])
def test_free_text_is_one_line_that_fits(bad):
    with pytest.raises(ValueError, match="plain text on one line"):
        validate_value("office.president_duties", bad)


def test_every_free_text_rule_but_the_term_is_plain_text():
    free = {k for k, s in REGISTRY.items() if s.kind == TEXT and not s.choices}
    assert free >= TERM_RULES
    for key in free - TERM_RULES - LOT_NUMBER_RULES - LOCATION_RULES:
        assert validate_value(key, "Plain words, numbers 12 and 34.") == (
            "Plain words, numbers 12 and 34."
        )


def test_the_board_records_an_office_duty():
    board = make_member(board=True)
    services.set_rule(
        key="office.treasurer_duties",
        value="Keeps the association's books and reports to the board.",
        citation="Bylaws Art. V, Sec. 5",
        actor=board,
    )
    from community.rules import rule

    assert rule("office.treasurer_duties").startswith("Keeps the association's books")


# --- Review 0.85.0 finding 8: invisible and line-breaking characters ------------------------

HIDDEN = [
    "C1 next line\u0085here",
    "C1 control\u0090here",
    "line\u2028separator",
    "paragraph\u2029separator",
    "right-to-left \u202eoverride",
    "left-to-right \u202dembedding",
    "isolate \u2066here\u2069",
    "zero\u200bwidth",
    "byte order\ufeffmark",
]


@pytest.mark.parametrize("bad", HIDDEN)
@pytest.mark.parametrize("key", ["office.president_duties", "tax.nonqualifying_accounts"])
def test_free_text_refuses_hidden_and_line_breaking_characters(key, bad):
    with pytest.raises(ValueError, match="no line breaks or hidden characters") as exc:
        validate_value(key, bad)
    assert "\\u" not in str(exc.value)  # plain words, never a code point


def test_ordinary_unicode_letters_and_punctuation_still_pass():
    text = "Garde les proc\xe8s-verbaux \u2013 signs certificates (Art. V \xa7 4)."
    assert validate_value("office.secretary_duties", text) == text


def test_the_board_cannot_store_a_hidden_character_and_nothing_is_recorded():
    from audit.models import AuditEvent
    from community.services import CommunityError

    board = make_member(board=True)
    before = AuditEvent.objects.filter(action__startswith="rule.").count()
    with pytest.raises(CommunityError, match="hidden characters"):
        services.set_rule(
            key="office.treasurer_duties",
            value="Keeps the books \u202eskoob",
            citation="Bylaws Art. V, Sec. 5",
            actor=board,
        )
    from community.rules import rule

    assert "\u202e" not in (rule("office.treasurer_duties") or "")
    assert AuditEvent.objects.filter(action__startswith="rule.").count() == before


def test_a_lot_number_list_takes_only_lot_numbers():
    # 0.125: tax.nonresidential_lots (review EXP-001, BUG-004).
    assert {"tax.nonresidential_lots"} == LOT_NUMBER_RULES
    assert validate_value("tax.nonresidential_lots", "12 40, 41") == "12 40, 41"
    assert validate_value("tax.nonresidential_lots", "") == ""
    for bad in ("12-14", "12A", "Plain words", "1 \u00b2", ",", " , "):
        with pytest.raises(ValueError):
            validate_value("tax.nonresidential_lots", bad)
