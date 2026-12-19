"""Amendment voting release 3 (owner 2026-12-18, D-AMEND-RECORD): the
instrument to sign and record, the signing and recording dates, when each
passed amendment takes effect (Declaration on recording, 68 Pa.C.S.
§ 5219(c); Bylaws on certification), the one-year challenge window
(§ 5219(b)), and the documents as amended (pages, next ballot, assistant)."""

import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from arc.tests.test_paper_inbox import png_bytes
from community.models_assistant import AssistantPassage
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from governance import amendment_record as record
from governance import amendments
from governance.models import AmendmentRecord
from governance.tests.test_amendments import (
    NEW_TEXT,
    TODAY_TEXT,
    _after_close,
    _ballot,
    _change,
    _events,
    _home,
    _open,
)
from governance.tests.test_amendments import w as amendment_world  # noqa: F401

pytestmark = pytest.mark.django_db

DECL_TODAY = "Each Owner shall keep the Lot in good repair."
DECL_NEW = "Each Owner shall keep the Lot and its driveway in good repair."


def _passage(kind, section, text, position):
    AssistantPassage.objects.create(
        source="document",
        kind=kind,
        title=kind.title(),
        label=f"{kind.title()} § {section}",
        url="/documents/1/",
        text=text,
        position=position,
        section=section,
    )


@pytest.fixture
def rw(amendment_world):  # noqa: F811
    """A certified ballot: a Bylaws change, a Declaration change and a
    Declaration strike, all passed (4 of 5 homes For)."""
    w = amendment_world
    _passage("bylaws", "3.2", TODAY_TEXT, 0)
    _passage("declaration", "7.1", DECL_TODAY, 1)
    _passage("declaration", "7.2", "Clotheslines are not allowed.", 2)
    ballot = _open(
        w,
        _ballot(
            w,
            _change(),
            _change(
                document="declaration",
                section="7.1",
                current_text=DECL_TODAY,
                proposed_text=DECL_NEW,
            ),
            _change(
                document="declaration",
                kind="strike",
                section="7.2",
                current_text="Clotheslines are not allowed.",
                proposed_text="",
                applies_instead="The Rules and Regulations.",
            ),
        ),
    )
    rows = amendments.amendments(ballot)
    for user in [w["board"], *w["owners"][:3]]:
        amendments.cast(ballot, lot_id=_home(user), choices={a.pk: "for" for a in rows}, actor=user)
    w["ballot"] = ballot
    return w


def _png():
    return SimpleUploadedFile("recorded.png", png_bytes(), content_type="image/png")


def _certify(w):
    amendments.certify(w["ballot"], actor=w["owners"][3])
    return timezone.localdate()


def test_bylaws_take_effect_on_certification_declaration_on_recording(rw):
    with _after_close(rw):
        day = _certify(rw)
        st = record.status(rw["ballot"])
        assert st["certified_on"] == day and st["to_record"]
        by_label = {p["amendment"].label: p for p in st["passed"]}
        assert by_label["Bylaws § 3.2"]["effective_on"] == day
        assert by_label["Declaration § 7.1"]["effective_on"] is None
        bylaws = {s["section"]: s for s in record.as_amended("bylaws")}
        assert bylaws["3.2"]["text"] == NEW_TEXT and bylaws["3.2"]["amended_on"] == day
        decl = {s["section"]: s for s in record.as_amended("declaration")}
        assert decl["7.1"]["text"] == DECL_TODAY and decl["7.1"]["amended_on"] is None
        # The next ballot's "today's text" is the Bylaws as amended.
        assert {s["section"]: s["text"] for s in amendments.library_sections("bylaws")} == {
            "3.2": NEW_TEXT
        }


def test_only_the_board_signs_and_records_in_order(rw):
    ballot = rw["ballot"]
    with pytest.raises(record.RecordError, match="not certified"):
        record.record_signed(ballot, on=timezone.localdate(), office="President", actor=rw["board"])
    with _after_close(rw):
        day = _certify(rw)
        for who in (rw["owners"][0], rw["manager"], rw["owners"][3]):
            with pytest.raises(PermissionDenied):
                record.record_signed(ballot, on=day, office="President", actor=who)
        with pytest.raises(record.RecordError, match="signed it first"):
            record.record_recorded(
                ballot, on=day, instrument="2027-000123", uploaded=_png(), actor=rw["board"]
            )
        with pytest.raises(record.RecordError, match="future"):
            record.record_signed(
                ballot, on=day + datetime.timedelta(days=1), office="President", actor=rw["board"]
            )
        with pytest.raises(record.RecordError, match="after the count"):
            record.record_signed(
                ballot, on=day - datetime.timedelta(days=5), office="President", actor=rw["board"]
            )
        record.record_signed(ballot, on=day, office="President", actor=rw["board"])
        # A second signing date corrects the first only with a reason.
        with pytest.raises(record.RecordError, match="say why"):
            record.record_signed(ballot, on=day, office="President", actor=rw["board"])
        with pytest.raises(record.RecordError, match="recorded copy"):
            record.record_recorded(ballot, on=day, instrument="2027-000123", actor=rw["board"])
        with pytest.raises(record.RecordError, match="instrument number"):
            record.record_recorded(
                ballot, on=day, instrument=" ", uploaded=_png(), actor=rw["board"]
            )
        row = record.record_recorded(
            ballot, on=day, instrument="2027-000123", uploaded=_png(), actor=rw["board"]
        )
        st = record.status(ballot)
        assert st["recorded"].pk == row.pk and st["challenge_ends"] == record.challenge_ends(day)
        assert all(p["effective_on"] == day for p in st["passed"])
        decl = {s["section"]: s for s in record.as_amended("declaration")}
        assert decl["7.1"]["text"] == DECL_NEW
        assert decl["7.2"]["deleted"] and "Rules and Regulations" in decl["7.2"]["text"]
    assert _events("amendment.signed") == 1 and _events("amendment.recorded") == 1


def test_records_are_never_changed(rw):
    from django.db import DatabaseError, connection, transaction

    with _after_close(rw):
        _certify(rw)
        row = record.record_signed(
            rw["ballot"], on=timezone.localdate(), office="President", actor=rw["board"]
        )
    from core.append_only import AppendOnlyError

    with pytest.raises(AppendOnlyError), system_access("t"):
        AmendmentRecord.objects.filter(pk=row.pk).update(office="Secretary")
    # The database refuses it too (trigger).
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cur:
        cur.execute("UPDATE governance_amendmentrecord SET office = 'x' WHERE id = %s", [row.pk])


def test_the_recorded_copy_is_filed_for_the_board_and_read_from_the_amendment(rw):
    from community import assistant, docread
    from documents.models import Category, Visibility

    with _after_close(rw):
        day = _certify(rw)
        record.record_signed(rw["ballot"], on=day, office="President", actor=rw["board"])
        row = record.record_recorded(
            rw["ballot"], on=day, instrument="2027-000123", uploaded=_png(), actor=rw["board"]
        )
        doc = row.document
        assert doc.category == Category.GOVERNING and doc.visibility == Visibility.BOARD
        assert doc.dated_on == day
        assert doc.pk in {d.pk for d in docread.sources().amendments}
        # The assistant reads the amendment itself, never the stamped scan.
        assert doc.pk not in {d.pk for _k, d in assistant.documents()}
        passages = assistant.amended_passages()
        labels = {p["label"] for p in passages}
        assert f"Declaration § 7.1 (amended {day.isoformat()})" in labels
        assert f"Bylaws § 3.2 (amended {day.isoformat()})" in labels
        assert all(p["amends"] and p["dated"] == day for p in passages)


def test_a_ballot_with_only_bylaws_passed_is_not_recorded(amendment_world):  # noqa: F811
    w = amendment_world
    ballot = _open(w, _ballot(w, _change()))
    (a,) = amendments.amendments(ballot)
    for user in [w["board"], *w["owners"][:2]]:
        amendments.cast(ballot, lot_id=_home(user), choices={a.pk: "for"}, actor=user)
    with _after_close(w):
        amendments.certify(ballot, actor=w["owners"][3])
        assert not record.status(ballot)["to_record"]
        with pytest.raises(record.RecordError, match="No Declaration amendment passed"):
            record.record_signed(
                ballot, on=timezone.localdate(), office="President", actor=w["board"]
            )


def test_the_instrument_holds_every_passed_amendment_and_every_home(rw, client):
    url = reverse("amendment_instrument", args=[rw["ballot"].pk])
    with _after_close(rw):
        client.force_login(rw["board"])
        r = client.get(url)  # not certified yet: back to the page
        assert r.status_code == 302
        _certify(rw)
        r = client.get(url)
        assert r.status_code == 200 and r["Content-Type"] == "application/pdf"
        assert r["Cache-Control"] == "private, no-store"
        text = pdf_text(r.content)
        assert "Amendment to the Bylaws and the Declaration" in text
        assert "driveway" in text and "is deleted" in text
        assert "Acknowledgment" in text and "5219(e)" in text
        assert "Exhibit: homes and record owners" in text
        for who in (rw["owners"][0], rw["manager"], rw["owners"][3]):
            client.force_login(who)
            assert client.get(url).status_code == 404


def test_the_ballot_page_and_the_as_amended_page(rw, client):
    ballot_url = reverse("amendment_ballot", args=[rw["ballot"].pk])
    with _after_close(rw):
        day = _certify(rw)
        client.force_login(rw["board"])
        page = client.get(ballot_url).content.decode()
        assert 'data-testid="recording"' in page and 'data-testid="instrument"' in page
        r = client.post(
            reverse("amendment_signed", args=[rw["ballot"].pk]),
            {"on": day.isoformat(), "office": "President"},
        )
        assert r.status_code == 302
        r = client.post(
            reverse("amendment_recorded", args=[rw["ballot"].pk]),
            {"on": day.isoformat(), "instrument": "2027-000123", "file": _png()},
        )
        assert r.status_code == 302
        assert record.status(rw["ballot"])["recorded"].instrument == "2027-000123"
        client.force_login(rw["owners"][0])
        page = client.get(ballot_url).content.decode()
        assert "2027-000123" in page and "5219(b)" in page
        assert 'data-testid="instrument"' not in page  # the board's form only
        page = client.get(reverse("amendment_as_amended", args=["declaration"])).content.decode()
        assert "driveway" in page and "Deleted" in page and 'id="s-7.1"' in page
        assert client.get(reverse("amendment_as_amended", args=["rules"])).status_code == 404
        # Owners never post the recording.
        r = client.post(
            reverse("amendment_signed", args=[rw["ballot"].pk]),
            {"on": day.isoformat(), "office": "President"},
        )
        assert r.status_code == 404


def test_the_challenge_window_is_one_year():
    assert record.challenge_ends(datetime.date(2027, 3, 5)) == datetime.date(2028, 3, 5)
    assert record.challenge_ends(datetime.date(2028, 2, 29)) == datetime.date(2029, 2, 28)


def test_a_later_amendment_of_the_same_section_wins():
    class A:
        def __init__(self, ballot_id, text):
            self.ballot_id, self.position, self.document = ballot_id, 1, "bylaws"
            self.kind, self.section, self.proposed_text = "change", "3.2", text
            self.moves_to_document, self.moves_to_section = "", ""
            self.current_text, self.applies_instead = "", ""

    base = [{"section": "3.2", "text": "old"}, {"section": "10.1", "text": "x"}]
    one, two = datetime.date(2027, 1, 1), datetime.date(2028, 1, 1)
    out = record.as_amended("bylaws", base, effective=[(A(1, "first"), one), (A(2, "second"), two)])
    assert [(s["section"], s["text"], s["amended_on"]) for s in out] == [
        ("3.2", "second", two),
        ("10.1", "x", None),
    ]
