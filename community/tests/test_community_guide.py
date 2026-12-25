"""The Community guide (D-COMMUNITY-GUIDE, owner 2026-12-18): the board fills in everyday
facts (trash, utilities, the township), owners read them as one page, Acorn answers from
them with the month they were checked, and the board adds its own questions and answers from
what Acorn couldn't answer. Fictional places only (Lakeview Township, Hillcrest Disposal)."""

from __future__ import annotations

import datetime
import json

import pytest
from django.db import DatabaseError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import assistant
from community import community_guide as cg
from community import guide_catalogue as catalogue
from community.models import AssistantPassage, AssistantQuestion, GuideEntry
from community.tests.factories import LotFactory, make_member
from core import policy
from core.append_only import AppendOnlyError

pytestmark = pytest.mark.django_db


@pytest.fixture
def board():
    return make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])


@pytest.fixture
def owner():
    return make_member(lots=[LotFactory(street_address="2 Bravo Way")])


def _trash(actor, **extra):
    return cg.save_topic(
        "trash_day",
        values={"pickup_day": "Tuesday", "hauler": "Hillcrest Disposal"},
        runner="Lakeview Township",
        link="hillcrest.example",
        actor=actor,
        **extra,
    )


def _off(key="community_guide"):
    from core.models import FeatureSetting

    FeatureSetting.objects.update_or_create(key=key, defaults={"enabled": False})


# --- The catalogue --------------------------------------------------------------------------


def test_catalogue_has_every_topic_once_with_its_section():
    assert len(catalogue.TOPICS) == 128
    assert len({t.key for t in catalogue.TOPICS}) == 128
    assert sum(1 for t in catalogue.TOPICS if t.pack == "pa") == 19
    sections = {s.key for s in catalogue.SECTIONS}
    assert all(t.section in sections for t in catalogue.TOPICS)
    assert all(t.fields and t.asks for t in catalogue.TOPICS)
    for t in catalogue.TOPICS:  # a hint says where to look, never an answer
        assert "555" not in t.hint and "@" not in t.hint


def test_state_pack_none_hides_the_pennsylvania_topics():
    from community.models import GoverningRule

    assert "homestead" in {t.key for t in cg.topics()}
    GoverningRule.objects.create(key="guide.state_pack", value="none")
    keys = {t.key for t in cg.topics()}
    assert "homestead" not in keys and "trash_day" in keys


# --- Saving ---------------------------------------------------------------------------------


def test_board_saves_a_topic_and_every_save_is_a_new_row(board):
    first = _trash(board)
    assert first.checked_on == timezone.localdate()
    assert first.link == "https://hillcrest.example"
    second = cg.save_topic("trash_day", values={"pickup_day": "Wednesday"}, actor=board)
    assert GuideEntry.objects.filter(key="trash_day").count() == 2
    assert cg.current()["trash_day"].pk == second.pk
    assert [h.pk for h in cg.history("trash_day")] == [second.pk, first.pk]
    event = AuditEvent.objects.filter(action="community_guide.saved").latest("id")
    assert event.metadata == {"key": "trash_day", "kind": "topic"}  # never the text


def test_entries_are_append_only(board):
    entry = _trash(board)
    entry.note = "changed"
    with pytest.raises(AppendOnlyError):
        entry.save()
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cur:
        cur.execute("UPDATE community_guideentry SET note = 'x'")


def test_only_the_board_edits(owner):
    with pytest.raises(policy.PermissionDenied):
        _trash(owner)
    assert not GuideEntry.objects.exists()


def test_a_neighbors_email_and_a_strange_link_are_refused(board):
    with pytest.raises(cg.GuideError, match="personal email"):
        cg.save_topic("trash_day", values={"hauler": "call casey@gmail.com"}, actor=board)
    for bad in ("javascript:alert(1)", "https://user:pw@example.com", "ftp://example.com"):
        with pytest.raises(cg.GuideError):
            cg.save_topic("trash_day", values={"pickup_day": "Tuesday"}, link=bad, actor=board)
    assert cg.clean_link("http://lakeview.example/trash") == "https://lakeview.example/trash"


def test_a_rule_reads_as_a_warning_not_a_refusal(board):
    assert cg.warnings("Cans must be kept in the garage")
    assert not cg.warnings("Pickup is Tuesday")


def test_still_right_and_switch_off(board):
    entry = _trash(board)
    old = entry.checked_on - datetime.timedelta(days=400)
    GuideEntry.objects.create(**{**_fields(entry), "checked_on": old})
    assert cg.get_item("trash_day").stale
    cg.mark_checked("trash_day", actor=board)
    assert not cg.get_item("trash_day").stale
    cg.switch("fireworks", off=True, actor=board)
    assert cg.get_item("fireworks").switched_off
    assert "fireworks" not in {i.key for i in cg.items()}


def _fields(entry) -> dict:
    return {
        f: getattr(entry, f)
        for f in (
            "key",
            "section",
            "values",
            "note",
            "runner",
            "link",
            "check_months",
        )
    }


# --- Board questions and answers ---------------------------------------------------------------


def test_board_adds_a_question_and_answer(board):
    entry = cg.save_answer(
        None,
        question="Where does the school bus stop?",
        answer="At the corner of Hillcrest Drive and Morgan Lane.",
        wordings="bus stop\nwhere do kids get the bus\nbus stop",
        section="schools",
        runner="Lakeview School District",
        actor=board,
    )
    assert entry.key == "qa-1"
    assert entry.wordings == "bus stop\nwhere do kids get the bus"
    second = cg.save_answer(None, question="Is there a pool?", answer="No.", actor=board)
    assert second.key == "qa-2"
    cg.remove_answer("qa-2", actor=board)
    assert [i.key for i in cg.items() if i.is_qa] == ["qa-1"]


# --- What Acorn reads -------------------------------------------------------------------------


def test_acorn_reads_filled_topics_with_the_check_date_and_who_runs_them(board):
    _trash(board)
    cg.save_answer(None, question="Who plows our street?", answer="The township.", actor=board)
    assistant.ensure_library(force=True)
    rows = AssistantPassage.objects.filter(source="community")
    assert rows.count() == 2
    trash = rows.get(label__contains="Trash pickup")
    assert trash.label == "Community guide: Trash and recycling: Trash pickup"
    assert "Pickup day: Tuesday" in trash.text
    assert f"Checked {timezone.localdate():%B %Y}." in trash.text
    assert "Run by Lakeview Township, so check with them for changes." in trash.text
    assert trash.url.startswith(reverse("community_guide"))
    found = assistant.find("When is trash day?")
    assert found and found[0].source == "community"


def test_a_saved_answer_rebuilds_the_library(board):
    assistant.ensure_library(force=True)
    before = assistant.fingerprint()
    _trash(board)
    assert assistant.fingerprint() != before


def test_blank_and_switched_off_topics_are_not_in_the_library(board):
    cg.switch("trash_day", off=True, actor=board)
    assistant.ensure_library(force=True)
    assert not AssistantPassage.objects.filter(source="community").exists()


def test_a_stale_answer_says_it_may_be_out_of_date(board):
    entry = _trash(board)
    GuideEntry.objects.create(
        **{**_fields(entry), "checked_on": timezone.localdate() - datetime.timedelta(days=500)}
    )
    text = cg.passage_text(cg.get_item("trash_day"))
    assert "may be out of date" in text


def test_the_feature_off_leaves_the_guide_out_of_the_library(board):
    _trash(board)
    _off()
    assert cg.passages() == []


# --- Questions Acorn couldn't answer --------------------------------------------------------


def _asked(text, outcome="not_found"):
    AssistantQuestion.objects.create(audience="resident", text=text, outcome=outcome)


def test_unanswered_questions_are_grouped_by_the_topic_that_answers_them(board):
    for text in ("When is trash day?", "what day is trash pickup", "When is trash day?"):
        _asked(text)
    _asked("Can I park my RV in the driveway?")
    _asked("When is trash day?", outcome="answered")  # answered ones are left out
    gaps = cg.gaps()
    trash = next(g for g in gaps if g.topic and g.topic.key == "trash_day")
    assert trash.count == 3
    assert trash.question == "When is trash day?"
    assert gaps[0] is trash  # most asked first
    rv = next(g for g in gaps if "RV" in g.question)
    assert rv.rule_like
    _trash(board)  # filling the topic answers the group
    assert not any(g.topic and g.topic.key == "trash_day" for g in cg.gaps())


def test_a_board_answer_takes_its_wordings_off_the_list(board):
    _asked("Is there a farmers market nearby?")
    assert any("farmers market" in g.question for g in cg.gaps())
    cg.save_answer(
        None,
        question="Is there a farmers market nearby?",
        answer="Saturdays in Lakeview.",
        actor=board,
    )
    assert not any("farmers market" in g.question for g in cg.gaps())


# --- Importing ------------------------------------------------------------------------------


def test_import_fills_blank_topics_only(board):
    cg.save_topic("water", values={"company_or_authority": "Board's own words"}, actor=board)
    data = {
        "topics": {
            "trash_day": {"values": {"Pickup day": "Tuesday"}, "runner": "Lakeview Township"},
            "water": {"values": {"Company or authority": "Imported"}},
            "nope": {"values": {"x": "y"}},
        },
        "answers": [{"question": "Who plows?", "answer": "The township.", "wordings": ["plow"]}],
        "switch_off": ["fireworks", "trash_day"],
    }
    done = cg.import_answers(json.dumps(data).encode(), actor=board)
    # A topic filled from the file and listed as switched off comes in switched off with its
    # answers (how an export writes one, catch-up #328 SIR-509).
    assert done == {"filled": 1, "kept": 1, "added": 1, "off": 2, "skipped": 1}
    assert cg.current()["trash_day"].values == {"pickup_day": "Tuesday"}
    assert cg.current()["trash_day"].switched_off
    assert cg.current()["water"].values["company_or_authority"] == "Board's own words"
    assert cg.get_item("fireworks").switched_off
    again = cg.import_answers(json.dumps(data).encode(), actor=board)
    assert again["filled"] == again["added"] == 0


# --- Exporting (owner 2026-12-19: "add an export of the answers as well") --------------------


def _fill_for_export(board):
    _trash(board, note="Bins out by 6 AM.")
    cg.save_answer(
        None,
        question="Who plows the streets?",
        answer="The township plows them.",
        wordings="who plows\nsnow plow",
        runner="Lakeview Township",
        actor=board,
    )
    cg.switch("fireworks", off=True, actor=board)
    cg.save_topic("water", values={"company_or_authority": "Lakeview Water"}, actor=board)
    # Switched off after filling: off, and its answers kept in the export (catch-up #328).
    cg.switch("water", off=True, actor=board)


def test_export_holds_every_answer_in_the_import_format(board):
    _fill_for_export(board)
    gone = cg.save_answer(None, question="Old question?", answer="Old answer.", actor=board)
    cg.remove_answer(gone.key, actor=board)
    data = cg.export_answers(actor=board)
    assert set(data) == {"version", "topics", "answers", "switch_off"}
    trash = data["topics"]["trash_day"]
    assert trash["values"] == {"Pickup day": "Tuesday", "Hauler": "Hillcrest Disposal"}
    assert trash["runner"] == "Lakeview Township"
    assert trash["link"] == "https://hillcrest.example"
    assert trash["note"] == "Bins out by 6 AM."
    assert trash["checked_on"] == timezone.localdate().isoformat()
    # Blank topics are left out; a switched-off one with answers keeps them (SIR-509).
    assert list(data["topics"]) == ["trash_day", "water"]
    assert data["topics"]["water"]["values"] == {"Company or authority": "Lakeview Water"}
    assert [a["question"] for a in data["answers"]] == ["Who plows the streets?"]
    assert data["answers"][0]["wordings"] == ["who plows", "snow plow"]
    assert data["switch_off"] == ["fireworks", "water"]
    event = AuditEvent.objects.filter(action="community_guide.exported").get()
    assert event.metadata == {"topics": 2, "answers": 1, "off": 2}


def test_an_export_imported_into_an_empty_guide_gives_the_same_guide(board):
    with transaction.atomic():
        _fill_for_export(board)
        first = cg.export_answers(actor=board)
        transaction.set_rollback(True)
    assert not GuideEntry.objects.exists()
    done = cg.import_answers(json.dumps(first).encode(), actor=board)
    assert done == {"filled": 2, "kept": 0, "added": 1, "off": 2, "skipped": 0}
    assert cg.export_answers(actor=board) == first
    # Importing it again over the same guide changes nothing.
    again = cg.import_answers(json.dumps(first).encode(), actor=board)
    assert again["filled"] == again["added"] == again["off"] == 0


def test_only_the_board_exports(owner):
    with pytest.raises(policy.PermissionDenied):
        cg.export_answers(actor=owner)


def test_board_downloads_the_export_and_owners_cannot(client, board, owner):
    _trash(board)
    client.force_login(owner)
    assert client.get(reverse("community_guide_export")).status_code == 403
    client.force_login(board)
    manage = client.get(reverse("community_guide_manage")).content.decode()
    assert 'data-testid="guide-export-link"' in manage
    response = client.get(reverse("community_guide_export"))
    assert response.status_code == 200
    assert response["Content-Type"].startswith("application/json")
    assert response["Content-Disposition"].startswith('attachment; filename="community-guide-')
    assert response["Cache-Control"] == "no-store"
    data = json.loads(response.content)
    assert data["topics"]["trash_day"]["values"]["Pickup day"] == "Tuesday"
    assert client.post(reverse("community_guide_export")).status_code == 405


def test_a_refused_import_names_the_topic_and_field_and_keeps_the_paste(client, board):
    steps = "x" * (cg.MAX_VALUE + 32)
    data = {
        "topics": {
            "trash_day": {"values": {"Pickup day": "Tuesday"}},
            "new_owner": {"values": {"Steps": steps}},
        }
    }
    with pytest.raises(cg.GuideError) as err:
        cg.import_answers(json.dumps(data).encode(), actor=board)
    message = str(err.value)
    assert "(new_owner), Steps: 332 characters" in message
    assert "Nothing was imported" in message or "nothing was imported" in message
    assert not GuideEntry.objects.exists()  # all or nothing
    long_answer = {"answers": [{"question": "Who plows?", "answer": "y" * (cg.MAX_NOTE + 1)}]}
    with pytest.raises(cg.GuideError, match='Answer "Who plows\\?"'):
        cg.import_answers(json.dumps(long_answer).encode(), actor=board)
    client.force_login(board)
    pasted = json.dumps(data)
    response = client.post(reverse("community_guide_import"), {"answers": pasted})
    assert response.status_code == 400
    page = response.content.decode()
    assert "Steps: 332 characters" in page
    assert "x" * cg.MAX_VALUE in page  # the paste is still in the box to fix


def test_import_refuses_what_isnt_a_guide_file(board):
    for raw in (b"not json", b"[1, 2]", b"x" * (cg.MAX_IMPORT_BYTES + 1)):
        with pytest.raises(cg.GuideError):
            cg.import_answers(raw, actor=board)


def test_import_keeps_a_topic_the_board_switched_off(board):
    # 0.140.0 review BUG-001: switching a topic off is the board's edit; import keeps it.
    cg.switch("schools", off=True, actor=board)
    data = {"topics": {"schools": {"values": {"School district": "Lakeview School District"}}}}
    done = cg.import_answers(json.dumps(data).encode(), actor=board)
    assert done["kept"] == 1 and done["filled"] == 0
    assert cg.current()["schools"].switched_off


def test_import_adds_a_repeated_question_once_and_brings_back_a_removed_one(board):
    # 0.140.0 review BUG-002.
    cg.save_answer(None, question="Is there a pool?", answer="No.", actor=board)
    cg.remove_answer("qa-1", actor=board)
    spec = {"question": "Is there a pool?", "answer": "No, there is no pool."}
    plow = {"question": "Who plows?", "answer": "The township."}
    done = cg.import_answers(json.dumps({"answers": [spec, plow, plow]}).encode(), actor=board)
    assert done["added"] == 2 and done["kept"] == 1
    assert sorted(i.question for i in cg.items() if i.is_qa) == ["Is there a pool?", "Who plows?"]


def test_import_of_the_wrong_shape_is_a_form_error(board):
    # 0.140.0 review BUG-003: never a server error; a topic with nothing usable is skipped.
    for data in ({"topics": [1]}, {"answers": 3}, {"switch_off": "fireworks"}):
        with pytest.raises(cg.GuideError):
            cg.import_answers(json.dumps(data).encode(), actor=board)
    data = {
        "topics": {
            "trash_day": {"values": {"No such box": "x"}},
            "water": {"values": {"Company or authority": "Lakeview Water"}},
        }
    }
    done = cg.import_answers(json.dumps(data).encode(), actor=board)
    assert done["skipped"] == 1 and done["filled"] == 1


# --- Pages ----------------------------------------------------------------------------------


def test_owner_page_shows_filled_topics_only(client, board, owner):
    _trash(board)
    client.force_login(owner)
    page = client.get(reverse("community_guide")).content.decode()
    assert "Hillcrest Disposal" in page and "Run by Lakeview Township" in page
    assert "Natural gas" not in page  # blank
    assert "Edit the guide" not in page
    found = client.get(reverse("community_guide"), {"q": "hillcrest"}).content.decode()
    assert "1 answer for" in found
    help_page = client.get(reverse("help")).content.decode()
    assert 'data-testid="help-tile-community-guide"' in help_page


def test_owner_cannot_open_or_post_the_board_pages(client, owner):
    client.force_login(owner)
    for url in (
        reverse("community_guide_manage"),
        reverse("community_guide_edit", args=["trash_day"]),
        reverse("community_guide_answer"),
        reverse("community_guide_import"),
    ):
        assert client.get(url).status_code == 403
        assert client.post(url, {"action": "save", "v_pickup_day": "Monday"}).status_code == 403
    assert not GuideEntry.objects.exists()


def test_board_fills_in_a_topic_from_the_page(client, board):
    client.force_login(board)
    url = reverse("community_guide_edit", args=["trash_day"])
    assert client.get(url).status_code == 200
    response = client.post(
        url,
        {"action": "save", "v_pickup_day": "Tuesday", "runner": "Lakeview Township"},
    )
    assert response.status_code == 302
    assert cg.current()["trash_day"].values == {"pickup_day": "Tuesday"}
    bad = client.post(url, {"action": "save", "v_hauler": "x@gmail.com"})
    assert bad.status_code == 400 and b"personal email" in bad.content
    assert client.get(reverse("community_guide_edit", args=["nope"])).status_code == 404


def test_board_adds_an_answer_from_a_group_of_questions(client, board):
    _asked("Is there a farmers market nearby?")
    client.force_login(board)
    needs = client.get(reverse("community_guide_manage")).content.decode()
    assert "farmers market" in needs and 'data-testid="guide-gap-answer"' in needs
    form = client.get(
        reverse("community_guide_answer"),
        {"q": "Is there a farmers market nearby?", "w": ["farmers market?"], "n": "1"},
    ).content.decode()
    assert 'value="Is there a farmers market nearby?"' in form
    response = client.post(
        reverse("community_guide_answer"),
        {"question": "Is there a farmers market nearby?", "answer": "Saturdays.", "section": "qa"},
    )
    assert response.status_code == 302
    assert cg.current()["qa-1"].note == "Saturdays."
    for tab in ("all", "qa"):
        assert client.get(reverse("community_guide_manage"), {"tab": tab}).status_code == 200


def test_board_imports_from_the_page(client, board):
    client.force_login(board)
    data = json.dumps({"topics": {"trash_day": {"values": {"Pickup day": "Tuesday"}}}})
    response = client.post(reverse("community_guide_import"), {"answers": data})
    assert response.status_code == 302
    bad = client.post(reverse("community_guide_import"), {"answers": "nonsense"})
    assert bad.status_code == 400


def test_feature_off_closes_every_page(client, board):
    _off()
    client.force_login(board)
    for name in (
        "community_guide",
        "community_guide_manage",
        "community_guide_import",
        "community_guide_export",
    ):
        assert client.get(reverse(name)).status_code == 404
    assert b"help-tile-community-guide" not in client.get(reverse("help")).content


# --- Catch-up #328 / #331 (0.146 reviews) -----------------------------------------------------


def test_two_answers_to_one_question_both_come_back(board):
    with transaction.atomic():
        cg.save_answer(
            None, question="Who plows?", answer="The township, on its roads.", actor=board
        )
        cg.save_answer(
            None, question="Who plows?", answer="The HOA's contractor, on the lanes.", actor=board
        )
        first = cg.export_answers(actor=board)
        transaction.set_rollback(True)
    done = cg.import_answers(json.dumps(first).encode(), actor=board)
    assert done["added"] == 2
    assert cg.export_answers(actor=board)["answers"] == first["answers"]
    assert cg.import_answers(json.dumps(first).encode(), actor=board)["added"] == 0


def test_the_largest_guide_the_forms_allow_exports_a_file_the_import_takes(client, board):
    """CodeRabbit on 0.146: 100 answers of 2,000 characters made a file over the old
    200 KB import limit."""
    client.force_login(board)
    with transaction.atomic():
        for n in range(100):
            cg.save_answer(None, question=f"Question {n}?", answer="x" * cg.MAX_NOTE, actor=board)
        raw = client.get(reverse("community_guide_export")).content
        transaction.set_rollback(True)
    assert 200_000 < len(raw) <= cg.MAX_IMPORT_BYTES
    assert cg.import_answers(raw, actor=board)["added"] == 100


def test_an_older_export_never_brings_back_old_wording(board):
    """SIR-531: a question the guide already answers keeps the board's wording now."""
    entry = cg.save_answer(None, question="Who plows?", answer="The township.", actor=board)
    old = cg.export_answers(actor=board)
    cg.save_answer(entry.key, question="Who plows?", answer="The township, by 7 AM.", actor=board)
    done = cg.import_answers(json.dumps(old).encode(), actor=board)
    assert done["added"] == 0
    answers = cg.export_answers(actor=board)["answers"]
    assert [a["answer"] for a in answers] == ["The township, by 7 AM."]


def test_an_import_holds_the_topics_while_it_runs(board):
    """Catch-up #464: a topic saved meanwhile waits for the import, so it is never switched
    off with the newer answers hidden; each change takes the lock before it reads."""
    from unittest import mock

    taken = []
    real_topics, real_answers, real_now = cg._topics_lock, cg._answers_lock, cg.current

    def note(name, real):
        def call(*a, **kw):
            taken.append(name)
            return real(*a, **kw)

        return call

    with (
        mock.patch.object(cg, "_topics_lock", note("topics", real_topics)),
        mock.patch.object(cg, "_answers_lock", note("answers", real_answers)),
        mock.patch.object(cg, "current", note("read", real_now)),
    ):
        cg.import_answers(b'{"topics": {}, "answers": [], "switch_off": []}', actor=board)
        assert taken[:3] == ["topics", "answers", "read"]
        key = cg.topics()[0].key
        taken.clear()
        cg.switch(key, off=True, actor=board)
        assert taken[:2] == ["topics", "read"]
        taken.clear()
        cg.save_topic(key, values={}, note="Tuesdays", actor=board)
        assert taken[:2] == ["topics", "read"]


def test_a_question_past_its_keeping_time_is_no_gap(board):
    """Catch-up #412: the daily purge may not have run yet; Helper insights never offers it."""
    from community.rules import rule

    keep = int(rule("assistant.keep_days") or 0)
    row = AssistantQuestion.objects.create(
        audience="resident", text="When is the farmers market?", outcome="not_found"
    )
    assert any("farmers market" in g.question for g in cg.gaps())
    AssistantQuestion.objects.filter(pk=row.pk).update(
        asked_at=timezone.now() - datetime.timedelta(days=keep, hours=1)
    )
    old = timezone.now() - datetime.timedelta(days=keep + 30)
    assert not any("farmers market" in g.question for g in cg.gaps(since=old))
