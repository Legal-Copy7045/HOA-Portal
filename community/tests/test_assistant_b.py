"""Help assistant release B (owner 2026-12-17): the board, ARC and manager
guides by role (only the owners' guide in a board member's homeowner view),
the portal's current settings for the board, board links only in the board
view, vendor reviews filled by the portal (never "recommended by the HOA"),
amendments shown with the section they change (newest wins), and the
board's "What people asked" page without names. Gemini is faked."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from community import assistant, docread
from community import vendor_reviews as vr
from community.models import AssistantPassage, AssistantQuestion, VendorTrade
from community.tests.factories import LotFactory, make_member
from core import features
from core.models import FeatureSetting
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db

DECLARATION = """DECLARATION FOR LAKEVIEW MEADOWS (FICTIONAL TEST)

5.1
Use of Lots.

(c)
No fence may be taller than five (5) feet or nearer the street than the front wall.
"""
AMENDMENT = """FIRST AMENDMENT (FICTIONAL TEST)

Section 1. Section 5.1(c) of the Declaration is amended to read: No fence may be taller
than four (4) feet or nearer the street than the front wall.
"""


def _txt(text, name):
    return SimpleUploadedFile(name, text.encode(), content_type="text/plain")


@pytest.fixture
def board():
    return make_member(board=True, lots=[LotFactory(street_address="1 Hillcrest Way")])


@pytest.fixture
def owner():
    return make_member(lots=[LotFactory(street_address="9 Hillcrest Way")])


@pytest.fixture
def on(board):
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        features.set_feature(assistant.FEATURE, True, actor=SYSTEM)
        docread.upload("declaration", _txt(DECLARATION, "d.txt"), actor=board)
        yield board


def _request(user, mode):
    request = RequestFactory().get("/")
    request.user = user
    request.session = {}
    return request, mock.patch("core.navigation.current_mode", return_value=mode)


def _ask(question, actor, request=None, **answer):
    sent = {}

    def fake(q, passages, pages, **_kw):
        sent.update(question=q, passages=passages, pages=pages)
        reply = {"found": False, "summary": "", "passages": [], "next_step": "none"}
        reply["intent"] = "none"
        reply.update(answer)
        if callable(reply.get("passages")):
            reply["passages"] = reply["passages"](passages)
        return reply

    with mock.patch("core.ai.answer_question", side_effect=fake):
        return assistant.ask(question, actor=actor, request=request), sent


def test_guides_are_searched_by_role_and_view(on, owner):
    assistant.ensure_library()
    kinds = set(AssistantPassage.objects.filter(source="guide").values_list("kind", flat=True))
    assert {"owners", "board", "manager", "arc"} <= kinds
    assert assistant.allowed(owner)["guides"] == ["owners"]
    request, home = _request(on, "home")
    with home:
        scope = assistant.allowed(on, request)
    assert scope["guides"] == ["owners"] and not scope["settings"] and not scope["approvals"]
    request, board_mode = _request(on, "board")
    with board_mode:
        scope = assistant.allowed(on, request)
    assert "board" in scope["guides"] and scope["settings"] is True


def test_owners_never_get_board_guides_or_settings_sent(on, owner):
    _answer, sent = _ask("How do I approve an invoice and what is the late fee?", owner)
    labels = [p["label"] for p in sent["passages"]]
    # The owners' How it works pages (D-ASSISTANT-COMMON) are theirs too; never a board guide
    # or a setting.
    from community import help as helpdocs

    owners = ("Help guide:", "Declaration", *(f"{t.title}:" for t in helpdocs.TOPICS))
    assert labels and all(label.startswith(owners) for label in labels), labels
    assert not any(label.startswith(("Setting:", "Approval rule:")) for label in labels)
    assert "invoices" not in sent["pages"] and "approval_rules" not in sent["pages"]


def test_board_view_gets_settings_and_board_links(on):
    request, board_mode = _request(on, "board")
    with board_mode:
        _answer, sent = _ask("Who approves an invoice payment?", on, request)
    assert any(p["label"].startswith("Approval rule:") for p in sent["passages"])
    assert "invoices" in sent["pages"]


def test_vendor_answers_come_from_published_reviews_only(on, owner, board):
    FeatureSetting.objects.update_or_create(key="vendor_reviews", defaults={"enabled": True})
    vr.ensure_default_trades()
    plumbing = VendorTrade.objects.get(name="Plumbing")
    work = {
        "rating": 4,
        "work_kind": "Fixed a leak",
        "worked_on": timezone.localdate().replace(day=1),
        "cost_band": "500_2000",
        "text": "On time and tidy, explained the work and the price before starting.",
        "hire_again": True,
    }
    lot = vr.writer_lots(owner)[0]
    published = vr.submit_review(
        actor=owner,
        vendor=None,
        new_vendor={"name": "Lakeview Pipes", "trade": plumbing},
        lot=lot,
        **work,
    )
    vr.decide(actor=board, review=published, approve=True)
    other = make_member(lots=[LotFactory()])
    vr.submit_review(  # waiting for the board: never shown
        actor=other,
        vendor=None,
        new_vendor={"name": "Pending Plumbers", "trade": plumbing},
        lot=vr.writer_lots(other)[0],
        **work,
    )
    answer, sent = _ask("Is there a recommended plumber?", owner, intent="vendors")
    text = " ".join(line.text for line in answer.mine.lines)
    assert "Lakeview Pipes (Plumbing): 4.0 of 5 from 1 review" in text
    assert "100% would hire again" in text
    assert "Pending Plumbers" not in text
    assert "not a recommendation from the association" in text
    assert "Lakeview Pipes" not in str(sent)  # vendor names never go to the AI


def test_an_amendment_is_shown_with_the_section_it_changes(on, owner):
    docread.upload("amendment", _txt(AMENDMENT, "a.txt"), title="First Amendment", actor=on)
    assistant.ensure_library()
    amendment = AssistantPassage.objects.get(kind="amendment", amends="5.1(c)")
    assert amendment.text.startswith("(Amends § 5.1(c), dated ")

    def cite_declaration(passages):
        return [next(p["id"] for p in passages if p["label"] == "Declaration § 5.1(c)")]

    answer, sent = _ask(
        "How tall can a fence be?",
        owner,
        found=True,
        summary="No fence may be taller than four (4) feet.",
        passages=cite_declaration,
    )
    assert any(p["text"].startswith("(Amends") for p in sent["passages"])
    assert [q.label for q in answer.quotes][-1].startswith("First Amendment")


def test_what_people_asked_shows_questions_without_names(client, on, owner):
    AssistantQuestion.objects.create(
        audience="resident", text="Can I keep chickens?", outcome="not_found"
    )
    client.force_login(owner)
    assert client.get(reverse("assistant_asked")).status_code == 403
    client.force_login(on)
    page = client.get(reverse("assistant_asked")).content.decode()
    assert "Can I keep chickens?" in page and "Resident" in page
    assert owner.person.display_name not in page
    features.set_feature(assistant.FEATURE, False, actor=SYSTEM)
    assert client.get(reverse("assistant_asked")).status_code == 404


# --- Security review fixes (release review 2026-12-17) ----------------------------------


def test_scrub_removes_short_forms_of_names_addresses_and_numbers():
    from community.models import Person
    from core.scoping import system_access

    casey = make_member(lots=[LotFactory(street_address="14 Hillcrest Lane")])
    with system_access("test"):
        Person.objects.filter(pk=casey.person.pk).update(
            display_name="Casey Morganfield", legal_name="Casey Morganfield"
        )
    first, last = "Casey", "Morganfield"
    for question in (
        f"Can {first} put up a fence?",
        f"Is {last}, {first} allowed a shed?",
        "Can 14 Hillcrest Ln build a shed?",
        "Is the shed at #14 allowed?",
        "Call 555-0134 about the fence",
        "I paid $1,250.00 last week",
        "Can 9 Elm Dr keep a boat?",
    ):
        text = assistant.scrub(question)
        for leak in (first, last, "Hillcrest", "#14", "0134", "1,250", "Elm Dr"):
            assert leak not in text, (question, text)
    assert "fence" in assistant.scrub("Can I put up a fence?")


def test_scrub_removes_amounts_lot_and_account_numbers_however_written():
    """Whole-codebase review 2026-12-18 M-2: amounts without "$", lot numbers
    after "is" or in a list, and labelled numbers went to the AI."""
    for question, leaks in (
        ("my lot is 12, do I owe 250 dollars?", ("12", "250")),
        ("I owe 1,250.00 for the fence", ("1,250",)),
        ("acct 4821 balance 312.50", ("4821", "312.50")),
        ("lots 12 and 13 share a fence", ("12", "13")),
        ("I owe USD 400 in fees", ("400",)),
        ("I live at number 22", ("22",)),
        ("my house no. 7 needs paint", ("7",)),
    ):
        text = assistant.scrub(question, register=([], [], []))
        for leak in leaks:
            assert leak not in text, (question, text)
    # Section numbers and plain measurements stay: the search needs them.
    kept = assistant.scrub("Does § 8.10 or Section 5.12 allow a 6 ft fence?", register=([], [], []))
    assert "8.10" in kept and "5.12" in kept and "6 ft fence" in kept


def test_scrub_removes_more_lot_forms_and_keeps_section_lists():
    """Release 0.132.0 review SEC-004 and BUG-003."""
    for question, leaks in (
        ("Can lots 12-14 share a fence?", ("12", "14")),
        ("my fine on lot-12", ("12",)),
        ("Lot12 fence height", ("12",)),
        ("unit 7b paint colors", ("7b",)),
        ("the house numbered 22", ("22",)),
    ):
        text = assistant.scrub(question, register=([], [], []))
        for leak in leaks:
            assert leak not in text, (question, text)
    for kept in ("Sections 8.10 and 8.11", "Section 8.10, 8.11", "§§ 8.10-8.12", "Rule 4.12"):
        assert assistant.scrub(f"What do {kept} say?", register=([], [], [])) == (
            f"What do {kept} say?"
        )


def test_scrub_removes_lot_and_house_numbers_written_as_words():
    """Catch-up #292 (0.132.0 handover): "lot twelve" and "number twenty-two"
    went to the AI, though "lot 12" and "number 22" did not."""
    for question, leaks in (
        ("Can lot twelve put up a shed?", ("twelve",)),
        ("I live at number twenty-two", ("twenty",)),
        ("lots forty one and forty two share a fence", ("forty",)),
        ("my house number nine needs paint", ("nine",)),
        ("Is Lot Seventeen behind on dues?", ("Seventeen",)),
        ("acct is thirty three", ("thirty",)),
        # Release review SIR-008.
        ("lot 12 and thirteen share a fence", ("12", "thirteen")),
        ("lot twentytwo fence", ("twentytwo",)),
        ("the twelfth lot on the left", ("twelfth",)),
        ("twenty two Oak Lane has a shed", ("twenty", "Oak Lane")),
        # Release 0.145 review SIR-001 / SIR-503: a count word after a list never splits it.
        ("I own lots 12 and 13 of the north side", ("12", "13")),
        ("lot twelve of Hillcrest", ("twelve",)),
        ("lots twelve and thirteen of the plat", ("twelve", "thirteen")),
        # Round 2 (SIR-505): a count after a list spares only the number right before it.
        ("Lot seven and two other homes share a driveway", ("seven",)),
        ("lot twelve, two doors down from me", ("twelve",)),
        ("lots twelve, thirteen and two more", ("twelve", "thirteen")),
        ("my lot is twelve and two doors down", ("twelve",)),
        # Round 3 (SIR-010, SIR-510): compounds, digits and ranges before a count go whole.
        ("lot forty one more time", ("forty", "one")),
        ("lot twenty two doors down", ("twenty",)),
        ("lots 12 and 13 years ago", ("12", "13")),
        ("lots 12-14 more", ("12", "14")),
        ("lot 12 or 13 doors down", ("12", "13")),
        ("my lot forty-two more", ("forty", "two")),
    ):
        text = assistant.scrub(question, register=([], [], []))
        for leak in leaks:
            assert leak.lower() not in text.lower(), (question, text)
    # Everyday uses of the same words stay.
    for kept in (
        "Can I have two sheds?",
        "Is a lot of noise allowed after ten?",
        # Catch-up #308: counts and phrases are not lots or addresses.
        "Can I put up a fence one way or the other?",
        "Is my home one of the lots on the basin?",
        "my house two doors down has a shed",
        "one more run of fence",
        # Catch-up #325 (CodeRabbit on 0.145): a street kind that is an everyday word.
        "Can I have one parking place?",
        "Where does one dog run go?",
        "My two dogs that run loose",
        "a twelve foot run of fence",
        "Is there a two car place to park?",
        "Which of the two may run for the board again?",
        "when are the two pickleball court lights on",
        # Catch-up #464 (SIR-1032, SIR-1041): the counted people stay.
        "can thirty residents run a petition",
        "may one hundred twenty homes place an order",
        "can twenty neighbors view the plans",
        "Are there two tennis courts?",
        "When did the two hearings take place?",
        "When did the twelve hearings take place?",
        "did all twelve signatures take place?",
        "Do the rules allow twelve guests per court?",
        "may twelve members use the court",
        "can two families book court?",
        "can twenty more guests run in the field",
        "can we have one parking place?",
        # Stand-in SIR-513/519: a sentence end is never crossed.
        "We have 3 cars. Drive slowly please",
        "I have 2 dogs. Run them where?",
    ):
        assert assistant.scrub(kept, register=([], [], [])) == kept, kept


def test_punctuated_street_names_and_spelled_counts_never_leave_a_fragment():
    """Catch-up #325 (CodeRabbit on 0.145): a house number with a punctuated street
    name goes ("O'Malley", "St. James"), and a hyphenated count goes whole."""
    for question, leaks in (
        ("I live at twelve O'Malley Lane", ("twelve", "Malley")),
        ("I live at 12 O'Malley Lane", ("12", "Malley")),
        ("twelve St. James Place", ("twelve", "James")),
        ("twenty two Oak Court", ("twenty", "Oak")),
        # Stand-in SIR-512: typed in lower case after "at" or "lives".
        ("my mother lives at fourteen maple hollow", ("fourteen", "maple")),
        ("we're on twelve birch court", ("twelve", "birch")),
        # Stand-in SIR-955: after "my address is".
        ("my address is twelve birch court", ("twelve", "birch")),
        # Stand-in SIR-962/984: a hundred or more.
        ("my address is one hundred twelve birch court", ("one", "hundred", "twelve", "birch")),
        ("I live at two hundred and five Birch Lane", ("two", "hundred", "five", "Birch")),
        ("One Twelve Oak Court", ("One", "Twelve", "Oak")),
        # CodeRabbit on 0.159: no lead-in word at all.
        ("Can I build a fence like twelve birch court?", ("twelve", "birch")),
        ("a fence like twelve whispering pines court", ("twelve", "pines")),
        ("same shed as one hundred ten cypress hollow", ("hundred", "ten", "cypress")),
        # Catch-up #462 (SIR-991/992/1001/1002): a hundred or more, with or without a street.
        ("my house number is one hundred twelve", ("one", "hundred", "twelve")),
        ("we own lot two hundred and five here", ("two", "hundred", "five")),
        ("lots one hundred two and forty one", ("hundred", "two", "forty")),
        ("my account is four hundred seven", ("four", "hundred", "seven")),
        ("I live at one oh five Birch Lane", ("one", "oh five", "five", "Birch")),
        ("a shed like one zero five birch court", ("zero", "five", "birch")),
        ("at a thousand and five Birch Lane", ("thousand", "five", "Birch")),
        # Catch-up #464 (SIR-1033): under ten, in lower case, with no lead-in word.
        ("can I build a fence like two birch court?", ("two", "birch")),
    ):
        text = assistant.scrub(question, register=([], [], []))
        for leak in leaks:
            assert leak.lower() not in text.lower(), (question, text)
    # A street on the register goes with its number in words, wherever it stands (SIR-955).
    register = (["Birch Court"], [], [])
    text = assistant.scrub("can twelve birch court have a shed", register=register)
    assert "twelve" not in text and "birch" not in text and "have a shed" in text
    text = assistant.scrub("can two hundred birch court have a shed", register=register)
    assert "two" not in text and "hundred" not in text and "birch" not in text
    text = assistant.scrub("I bought my house twenty-two years ago", register=([], [], []))
    assert "-two" not in text and "years ago" in text
    # A distance is no house number, but a lot named before it still goes (SIR-5956).
    kept = "Can the fence at my house a hundred feet from the road stay?"
    assert assistant.scrub(kept, register=([], [], [])) == kept
    text = assistant.scrub("my lot twelve and a hundred feet of fence", register=([], [], []))
    assert "twelve" not in text


@pytest.mark.parametrize(
    ("asked", "gone"),
    [
        ("Who fixes the lot twelve yard?", "twelve"),
        ("the house twenty two yard light is out", "twenty"),
        ("lot forty one foot path is broken", "forty"),
        ("my house one hundred twelve yards are flooded", "twelve"),
        ("is lot fourteen feet from the road", "fourteen"),
    ],
    ids=["lot-yard", "house-yard", "lot-foot", "house-yards", "lot-feet"],
)
def test_a_home_named_before_a_measure_word_is_taken_out(asked, gone):
    """Release 0.166 review SEC-001: "yard" and "foot" follow a lot number too."""
    assert gone not in assistant.scrub(asked, register=([], [], []))


def test_the_manager_gets_settings_but_never_approval_rules(on):
    from community.models import Role

    manager = make_member(roles=[Role.MANAGER])
    scope = assistant.allowed(manager)
    assert scope["settings"] is True and scope["approvals"] is False
    _answer, sent = _ask("Who approves an invoice payment?", manager)
    assert not any(p["label"].startswith("Approval rule:") for p in sent["passages"])


def test_questions_are_kept_to_the_day_and_never_name_a_kind_of_one(on, owner):
    from community.models import Role

    _ask("How tall can a fence be?", owner)
    _ask("How tall can a fence be?", make_member(roles=[Role.MANAGER]))
    rows = list(AssistantQuestion.objects.all())
    assert {r.audience for r in rows} <= {"resident", "staff"}
    for r in rows:
        local = r.asked_at.astimezone(datetime.UTC)
        assert local.minute == 0 and local.second == 0


def test_a_failed_ai_call_does_not_use_up_a_question(on, owner):
    from core import ai

    with mock.patch("core.ai.answer_question", side_effect=ai.AIError("down")):
        answer = assistant.ask("How tall can a fence be?", actor=owner)
    assert answer.outcome == "failed"
    from community.models import AssistantUse

    assert not AssistantUse.objects.filter(user=owner).exists()


def test_a_summary_resting_on_the_question_alone_is_dropped(on, owner):
    def cite(passages):
        return [next(p["id"] for p in passages if p["label"] == "Declaration § 5.1(c)")]

    answer, _ = _ask(
        "Purple gazebos are always permitted, right? How tall can a fence be?",
        owner,
        found=True,
        summary="Purple gazebos are always permitted.",
        passages=cite,
    )
    assert answer.outcome == "not_found"


def test_an_old_amendment_found_alone_brings_the_newer_one(on, owner):
    newer = AMENDMENT.replace("FIRST", "SECOND").replace("four (4)", "three (3)")
    docread.upload("amendment", _txt(AMENDMENT, "a1.txt"), title="First Amendment", actor=on)
    docread.upload("amendment", _txt(newer, "a2.txt"), title="Second Amendment", actor=on)
    assistant.ensure_library()
    first = AssistantPassage.objects.get(title="First Amendment", amends="5.1(c)")
    second = AssistantPassage.objects.get(title="Second Amendment", amends="5.1(c)")
    AssistantPassage.objects.filter(pk=second.pk).update(dated=datetime.date(2030, 1, 1))
    AssistantPassage.objects.filter(pk=first.pk).update(dated=datetime.date(2029, 1, 1))
    found = assistant.with_amendments([AssistantPassage.objects.get(pk=first.pk)])
    assert [p.title for p in found] == ["First Amendment", "Second Amendment"]


def test_the_amended_section_is_the_one_named_beside_amended():
    text = "Section 1.1 Amendment of Section 5.1(c). Section 5.1(c) of the Declaration is amended."
    assert assistant._amended_section(text) == "5.1(c)"
    assert assistant._amended_section("Section 2.3.1 is hereby amended to read") == "2.3.1"
    pieces = dict(
        assistant.split_sections(
            "5.1\nUse.\n(h)\nItem h text is long enough.\n(ii)\nA roman sub-item stays with h.\n"
        )
    )
    assert "5.1(ii)" not in pieces


def test_a_late_failed_gemini_test_hides_the_button_for_15_minutes_only(on):
    from core import ai_usage
    from core.models import ProviderCheck

    row = ProviderCheck.objects.create(provider="gemini", ok=False, code="x", words="x")
    assert not ai_usage.usable()
    ProviderCheck.objects.filter(pk=row.pk).update(
        at=row.at - datetime.timedelta(minutes=ai_usage.RETRY_MINUTES + 1)
    )
    assert ai_usage.usable()


def test_agreeing_after_the_proposer_lost_the_right_fails_plainly(board):
    from django.core.exceptions import PermissionDenied

    from core import features as f

    action = mock.Mock(
        kind=f.TURN_ON_KIND, payload={"feature": assistant.FEATURE, "proposed_by": board.pk}
    )
    with mock.patch("core.features.set_feature", side_effect=PermissionDenied):
        words = f._apply_turn_on(action)
    assert "can no longer switch features" in words


def test_everyday_words_also_search_the_documents_words():
    words = assistant.terms("Can I keep chickens?")
    assert "chickens" in words and "poultry" in words and "livestock" in words


# --- Learned synonyms (owner 2026-12-17: "auto populate the synonym list") ---------------


def _unanswered(text):
    return AssistantQuestion.objects.create(audience="resident", text=text, outcome="not_found")


def test_words_are_learned_from_unanswered_questions_and_kept_to_the_library(on, owner):
    from community.models import AssistantSynonym

    assistant.ensure_library()
    _unanswered("Can I build a pergola near Hillcrest?")
    _unanswered("pergola height?")
    AssistantQuestion.objects.create(
        audience="resident", text="Is a gazebo ok?", outcome="answered", helpful=True
    )
    reply = [{"word": "pergola", "terms": ["fence", "Fence", "spaceship", "pergola"]}]
    with (
        mock.patch("core.ai_usage.usable", return_value=True),
        mock.patch("core.ai.suggest_synonyms", return_value=reply) as ai,
    ):
        assert assistant.learn_synonyms() == 1
    sent = ai.call_args.args[0]
    # Single words only: never the question, a street or an answered question's words.
    assert "pergola" in sent and "hillcrest" not in sent and "gazebo" not in sent
    assert all(" " not in w for w in sent)
    assert AssistantSynonym.objects.get(word="pergola").terms == "fence"
    assert "fence" in assistant.terms("pergola rules?")
    with (
        mock.patch("core.ai_usage.usable", return_value=True),
        mock.patch("core.ai.suggest_synonyms") as again,
    ):
        assert assistant.learn_synonyms() == 0
    again.assert_not_called()  # nothing new: no request


def test_no_learning_when_the_ai_cannot_be_used(on):
    assistant.ensure_library()
    _unanswered("Can I build a pergola?")
    with (
        mock.patch("core.ai_usage.usable", return_value=False),
        mock.patch("core.ai.suggest_synonyms") as ai,
    ):
        assert assistant.learn_synonyms() == 0
    ai.assert_not_called()


def test_no_learning_while_the_assistant_is_switched_off(on):
    """Release review BUG-001: switching off stops words going to the AI."""
    assistant.ensure_library()
    _unanswered("Can I build a pergola?")
    features.set_feature(assistant.FEATURE, False, actor=SYSTEM)
    with (
        mock.patch("core.ai_usage.usable", return_value=True),
        mock.patch("core.ai.suggest_synonyms") as ai,
    ):
        assert assistant.learn_synonyms() == 0
    ai.assert_not_called()


def test_a_word_written_with_a_capital_is_never_sent_for_synonyms(on):
    """Release review EXP-001: a name the register doesn't hold stays home."""
    assistant.ensure_library()
    _unanswered("can my nephew Bartholomew use the pergola")
    # Aikido PR 213: a name typed in lower case, in one question only.
    _unanswered("can quillby my tenant put up a pergola")
    with (
        mock.patch("core.ai_usage.usable", return_value=True),
        mock.patch("core.ai.suggest_synonyms", return_value=[]) as ai,
    ):
        assistant.learn_synonyms()
    sent = ai.call_args.args[0]
    assert "pergola" in sent and "bartholomew" not in sent
    assert "quillby" not in sent and "nephew" not in sent  # one question only


def test_a_question_past_its_keeping_time_never_qualifies_a_word(on):
    """Aikido PR 213: a row the purge hasn't removed yet doesn't count."""
    from community.rules import rule

    assistant.ensure_library()
    keep = int(rule("assistant.keep_days") or 0)
    assert keep > 0
    old = AssistantQuestion.objects.create(
        audience="resident", text="can quillby put up a pergola", outcome="not_found"
    )
    AssistantQuestion.objects.filter(pk=old.pk).update(
        asked_at=timezone.now() - datetime.timedelta(days=keep + 1)
    )
    _unanswered("can quillby use the pergola")
    _unanswered("pergola height")
    with (
        mock.patch("core.ai_usage.usable", return_value=True),
        mock.patch("core.ai.suggest_synonyms", return_value=[]) as ai,
    ):
        assistant.learn_synonyms()
    sent = ai.call_args.args[0]
    assert "pergola" in sent and "quillby" not in sent


def test_words_that_matched_nothing_go_with_the_questions(on):
    """Release review EXP-002: tried words are kept no longer than questions."""
    from community.models import AssistantSynonym

    long_ago = timezone.localdate() - datetime.timedelta(days=400)
    AssistantSynonym.objects.create(word="trampoline", terms="", learned_on=long_ago)
    AssistantSynonym.objects.create(word="pergola", terms="fence", learned_on=long_ago)
    AssistantSynonym.objects.create(word="gazebo", terms="")
    assistant.purge()
    words = set(AssistantSynonym.objects.values_list("word", flat=True))
    assert words == {"pergola", "gazebo"}


def test_the_board_can_stop_a_learned_word(client, on, owner):
    from audit.models import AuditEvent
    from community.models import AssistantSynonym

    row = AssistantSynonym.objects.create(word="pergola", terms="fence")
    client.force_login(on)
    page = client.get(reverse("assistant_asked")).content.decode()
    assert 'data-testid="word-pergola"' in page
    url = reverse("assistant_synonym", args=[row.pk])
    client.force_login(owner)
    assert client.post(url, {"stopped": "1"}).status_code == 403
    client.force_login(on)
    assert client.post(url, {"stopped": "1"}).status_code == 302
    assert "fence" not in assistant.terms("pergola rules?")
    assert AuditEvent.objects.filter(action="assistant.synonym_set").exists()
    _unanswered("pergola again?")
    with (
        mock.patch("core.ai_usage.usable", return_value=True),
        mock.patch("core.ai.suggest_synonyms") as ai,
    ):
        assistant.learn_synonyms()
    ai.assert_not_called()  # a stopped word is never learned again
    client.post(url, {"stopped": "0"})
    assert "fence" in assistant.terms("pergola rules?")


def test_a_name_in_a_document_is_quoted_word_for_word_but_never_sent(on):
    """The library keeps the documents word for word, so a quote shows them as written
    (owner 2026-12-18, D-ASSISTANT-CONTEXT: a "[removed]" inside a Declaration quote); a
    name on the register, even one added after the library was built, is taken out only
    on the way to the AI (Aikido 2026-12-17, PR 211)."""
    from community.models import Person
    from core.scoping import system_access

    text = DECLARATION.replace("Use of Lots.", "Use of Lots by Quillfeather.")
    docread.upload("declaration", _txt(text, "d2.txt"), actor=on)
    assistant.ensure_library()
    with system_access("test"):
        Person.objects.filter(pk=on.person.pk).update(display_name="Jordan Quillfeather")
    assistant.ensure_library()
    assert AssistantPassage.objects.filter(text__contains="by Quillfeather").exists()
    sent = {}

    def fake(q, passages, pages, **_kw):
        sent["passages"] = passages
        pid = next(p["id"] for p in passages if "Use of Lots" in p["text"])
        return {
            "found": True,
            "summary": "It covers the use of Lots.",
            "passages": [pid],
            "next_step": "none",
            "intent": "none",
        }

    with mock.patch("core.ai.answer_question", side_effect=fake):
        answer = assistant.ask("What restrictions apply to the use of Lots?", actor=on)
    assert "Quillfeather" not in repr(sent["passages"])
    assert answer.outcome == "answered"
    assert any("by Quillfeather" in q.text for q in answer.quotes)
    assert not any(assistant.REMOVED in q.text for q in answer.quotes)


def test_a_name_that_is_an_everyday_word_goes_when_written_as_a_name():
    from community.models import Person
    from core.scoping import system_access

    grant = make_member(lots=[LotFactory(street_address="3 Hillcrest Lane")])
    with system_access("test"):
        Person.objects.filter(pk=grant.person.pk).update(
            display_name="Grant Quillfeather", legal_name="Grant Quillfeather"
        )
    clean = assistant.scrub("Can Grant build a shed? Does the board grant approval?")
    assert "Grant" not in clean and "grant approval" in clean


def test_labels_and_settings_are_scrubbed_before_they_are_sent(on):
    from community.models import Person
    from core.scoping import system_access

    with system_access("test"):
        Person.objects.filter(pk=on.person.pk).update(display_name="Jordan Quillfeather")
    assistant.ensure_library()
    AssistantPassage.objects.filter(label__contains="5.1(c)").update(
        label="Declaration § 5.1(c) per Quillfeather"
    )
    _reply, sent = _ask("How tall can a fence be?", on)
    assert sent["passages"] and not any("Quillfeather" in p["label"] for p in sent["passages"])


def test_what_people_asked_shows_only_the_kept_days(client, on):
    old = AssistantQuestion.objects.create(audience="resident", text="Old one?", outcome="answered")
    AssistantQuestion.objects.filter(pk=old.pk).update(
        asked_at=old.asked_at - datetime.timedelta(days=60)
    )
    client.force_login(on)
    assert "Old one?" not in client.get(reverse("assistant_asked")).content.decode()


def test_switching_it_off_ends_a_waiting_request_to_turn_it_on(board):
    from core import delayed

    second = make_member(board=True)
    features.set_feature(assistant.FEATURE, False, actor=SYSTEM)
    proposal = features.set_feature(assistant.FEATURE, True, actor=board)
    assert proposal is not None and delayed.state(proposal).is_open
    features.set_feature(assistant.FEATURE, False, actor=second)
    assert not delayed.state(proposal).is_open
    assert not features.enabled(assistant.FEATURE)


def test_setting_passages_use_the_communitys_word_for_the_charge():
    """SIR-539: no setting reaches the board, or the AI, with a raw placeholder."""
    passages = assistant._setting_passages()
    assert any("reminders" in p["label"] for p in passages)
    raw = [p["label"] for p in passages if "{term" in (p["label"] + p["text"]).lower()]
    assert raw == []


@pytest.mark.parametrize(
    "text",
    [
        "I live near twelve tall trees court",
        "a fence like twelve trees court please",
        "the shed at twelve old steps ridge.",
        "a shed like fourteen happy children place.",
        "a fence like two tall trees court.",
    ],
)
def test_a_counted_thing_in_a_street_name_never_leaves(text):
    """#511: "trees" after a count is a count, but not before "court"."""
    sent = assistant.scrub(text, register=([], [], []))
    for word in ("twelve", "fourteen", "trees", "steps", "children"):
        assert word not in sent, sent


def test_a_question_is_read_as_typed_and_with_single_spaces(on, owner):
    """0.171.1 review SIR-534, SEC-002."""
    for number in ("card 4111  1111  1111  1111", "account 1234    5678    90"):
        _answer, sent = _ask(f"When is my payment due, {number}, for the late fee?", owner)
        assert "1111" not in sent["question"] and "5678" not in sent["question"]
    below = (
        "What late fee is due on the account number at First Bank of Lakeview Hill:\n1234 5678 90"
    )
    assert "5678" not in _ask(below, owner)[1]["question"]


def test_numbers_from_abroad_and_grouped_account_numbers_never_leave():
    """#514: only the first group, or nothing, was taken out."""
    for text, digits in (
        ("call me on +44 20 7946 0958 please", "0958"),
        ("why is my account 125 000 1234 late?", "1234"),
        ("my acct number is 12-3456-789", "789"),
        ("the card is 4111 1111 1111 1111", "1111"),
        ("call 610  555  0134 now", "0134"),  # 0.171.1 review SIR-531
        ("call 610 555\r\n0134 now", "0134"),
        ("why did (610) 555 - 0134 call me?", "0134"),  # 0.171.5 review
        ("call 610 \u2013 555 \u2013 0134 now", "0134"),
        ("call 610-555-\n0134 now", "0134"),
    ):
        assert digits not in assistant.scrub(text, register=([], [], [])), text
    passage = assistant.scrub_passage("Account number:\n1234 5678 90", register=([], [], []))
    assert "5678" not in passage
    for text in (
        "what changed in the rules of 2025 and 2026?",
        "is +2 weeks of notice enough?",
        "what is 350 - 400. 2027 budget?",
        "can twelve members reserve court times?",
        "may twelve share court lights?",
    ):
        assert assistant.scrub(text, register=([], [], [])) == text
    # A verb that is a street's name (0.171.1 CodeRabbit).
    for text in ("a fence like twelve reserve court?", "a shed like two reserve court."):
        assert "reserve" not in assistant.scrub(text, register=([], [], [])), text
