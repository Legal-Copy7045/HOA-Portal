# ruff: noqa: F811 (the two worlds are fixtures imported under their own names)
"""Meetings and amendment voting fixes (owner 2026-12-20): the Bylaws box gone from the vote
form, any meeting run on the live page, the guided amendment form, why the portal has no
sections of a document, the notice step shown as a step and not an error, and "Word it as a
motion"."""

from __future__ import annotations

import datetime
import re
from unittest import mock

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from governance import agenda, amendments, live_chair, live_meeting, motion_words
from governance import services as gov
from governance.models import Meeting
from governance.models_amendments import Amendment
from governance.tests.test_amendments import _ballot, _change, _noticed
from governance.tests.test_amendments import w as amend_w  # noqa: F401 (fixture)
from governance.tests.test_live_meeting_090 import _client, _post
from governance.tests.test_live_meeting_090 import w as live_w  # noqa: F401 (fixture)
from governance.voting_views import VoteForm

pytestmark = pytest.mark.django_db

DAY = datetime.timedelta(days=1)


# --- The vote form: the type says it all --------------------------------------------------------


def test_the_vote_form_has_no_bylaws_box_the_type_says_it(amend_w):
    form = VoteForm(user=amend_w["board"])
    assert "amends_bylaws" not in form.fields
    assert (
        "Amend the Bylaws follows 68 Pa.C.S. § 5306(a)(6)(ii)" in form.fields["vote_type"].help_text
    )
    # The service still files a Bylaws vote by its type.
    vote = gov.create_vote(
        title="Five directors",
        kind="formal",
        options=["For", "Against"],
        meeting=amend_w["meeting"],
        vote_type="bylaws_amendment",
        actor=amend_w["board"],
    )
    assert vote.amends_bylaws


# --- The guided amendment form ------------------------------------------------------------------


def test_the_amendment_form_asks_what_you_want_to_do_first(amend_w, client):
    ballot = _ballot(amend_w)
    client.force_login(amend_w["board"])
    html = client.get(reverse("amendment_add", args=[ballot.pk])).content.decode()
    assert "1. What do you want to do?" in html
    for kind in ("change", "rewrite", "strike", "add", "move"):
        assert f'data-testid="kind-{kind}"' in html
    # Each box names the changes it is for, so only those show.
    assert 'data-kinds="move"' in html and 'data-kinds="strike"' in html
    assert "js/amendment-form.js" in html and 'id="amend-today-text"' in html


def test_a_move_needs_no_target_document_it_goes_to_the_other_one(amend_w, client):
    ballot = _ballot(amend_w)
    client.force_login(amend_w["board"])
    r = client.post(
        reverse("amendment_add", args=[ballot.pk]),
        {
            "kind": "move",
            "document": "declaration",
            "section": "9.4",
            "current_text": "The Board may adopt rules for the use of common areas.",
            "moves_to_section": "7.9",
            "reason": "It is about how the board runs things.",
            "impact": "None: the rule stays as it is.",
            "special_matter": "no",
        },
    )
    assert r.status_code == 302
    a = Amendment.objects.get(ballot=ballot, kind="move")
    assert (a.document, a.moves_to_document, a.moves_to_section) == ("declaration", "bylaws", "7.9")
    assert a.proposed_text == a.current_text


def test_boxes_a_change_does_not_use_are_dropped(amend_w):
    ballot = _ballot(amend_w)
    a = amendments.save_amendment(
        ballot,
        _change(
            section="3.3",
            kind="strike",
            proposed_text="left over from another type",
            applies_instead="The Act.",
            moves_to_section="9.9",
        ),
        actor=amend_w["board"],
    )
    assert (a.proposed_text, a.moves_to_section, a.applies_instead) == ("", "", "The Act.")


# --- Why the portal has no sections of a document ------------------------------------------------


def test_the_page_says_the_document_is_not_listed_in_governing_documents(amend_w, client):
    status = amendments.library_status("declaration")
    assert status["why"] == "not_listed"
    assert "Uploading it to Documents isn't enough" in status["text"]
    assert status["fix_url"] == reverse("setup_step", args=["documents"])
    ballot = _ballot(amend_w)
    client.force_login(amend_w["board"])
    html = client.get(reverse("amendment_ballot", args=[ballot.pk])).content.decode()
    assert 'data-testid="no-sections-declaration"' in html
    assert "add it to Documents as the owners' copy" not in html
    # The reason is a Need: its own link to where it is set, and no second link (SIR-620).
    alert = html.split('data-testid="no-sections-declaration"', 1)[1].split("</div>", 1)[0]
    assert alert.count(reverse("setup_step", args=["documents"])) == 1 and "Fix it" not in alert


def _scan_status(scan):
    """library_status for a listed owners' copy whose file has no text, with the
    portal's own reading of the scan standing at ``scan`` (D-SCAN-TEXT)."""
    from documents.models import Visibility

    source = mock.Mock(visibility=Visibility.OWNERS, title="Declaration", pk=1)
    with (
        mock.patch("governance.amendments.refresh_library"),
        mock.patch("governance.amendments.library_base", return_value=[]),
        mock.patch("community.docread.sources") as sources,
        mock.patch("community.docread.readable", return_value=(True, "")),
        mock.patch("community.scantext.status", return_value=scan),
        mock.patch("community.models_assistant.AssistantPassage.objects") as passages,
    ):
        passages.filter.return_value.exists.return_value = False
        sources.return_value.single.get.return_value = source
        return amendments.library_status("declaration")


def test_a_scan_says_where_the_portals_own_reading_stands(amend_w):
    status = _scan_status({"text": "Scanned pages read. 3 lines to check against the page."})
    assert status["why"] == "no_text"
    text = str(status["text"])
    assert "is a scan" in text and "3 lines to check against the page" in text
    assert "Governing documents" in text and "Upload a copy with text" not in text


def test_a_scan_not_read_yet_says_the_portal_reads_it(amend_w):
    status = _scan_status(None)
    assert status["why"] == "no_text"
    assert "The portal reads scans by itself" in str(status["text"])


def test_the_page_builds_the_library_itself(amend_w):
    with mock.patch("community.assistant.ensure_library") as built:
        amendments.library_status("bylaws")
    built.assert_called_once()


# --- The notice: a step to do, not an error ------------------------------------------------------


def test_opening_before_the_notice_is_sent_is_information_with_the_date(amend_w, client):
    ballot = _ballot(amend_w)
    client.force_login(amend_w["board"])
    html = client.get(reverse("amendment_ballot", args=[ballot.pk])).content.decode()
    assert 'data-testid="open-step-send-notice"' in html and "Send the meeting's notice by" in html
    r = client.post(reverse("amendment_open", args=[ballot.pk]), {"closes_at": ""})
    shown = list(get_messages(r.wsgi_request))
    assert len(shown) == 1 and shown[0].level_tag == "info"
    assert str(shown[0]).startswith("Send the meeting's notice first, then open voting.")
    # Too late is still an error.
    Meeting.objects.filter(pk=amend_w["meeting"].pk).update(
        starts_at=timezone.now() + 5 * DAY, notice_sent_at=None
    )
    r = client.post(reverse("amendment_open", args=[ballot.pk]), {"closes_at": ""})
    shown = list(get_messages(r.wsgi_request))
    assert shown[-1].level_tag == "error"


def test_the_open_steps_show_the_notice_sent(amend_w, client):
    ballot = _ballot(amend_w)
    _noticed(amend_w["meeting"])
    client.force_login(amend_w["board"])
    html = client.get(reverse("amendment_ballot", args=[ballot.pk])).content.decode()
    assert "Meeting notice given" in html and 'data-testid="open-step-send-notice"' not in html


# --- Any meeting runs live -----------------------------------------------------------------------


def _owners_meeting(
    by, kind="annual", typed="1. Call to order\n2. Treasurer's report\n3. Election"
):
    m = gov.create_meeting(
        title="Annual meeting",
        kind=kind,
        location="Clubhouse",
        starts_at=timezone.now() + 5 * DAY,
        agenda=typed,
        actor=by,
    )
    Meeting.objects.filter(pk=m.pk).update(starts_at=timezone.now() - datetime.timedelta(minutes=5))
    m.refresh_from_db()
    return m


@pytest.mark.parametrize("kind", ["annual", "special", "committee"])
def test_an_owners_or_committee_meeting_starts_live_with_its_agenda(live_w, kind):
    b = live_w["board"]
    m = _owners_meeting(b[0], kind=kind)
    chair = _client(b[0])
    assert _post(chair, m, "start").status_code == 302
    assert live_meeting.live_of(m) is not None
    titles = [i.title for i in agenda.meeting_items(m)]
    assert titles == ["Call to order", "Treasurer's report", "Election"]
    assert not any(i.added_at_meeting or i.needs_decision for i in agenda.meeting_items(m))
    page = chair.get(reverse("meeting_live", args=[m.pk])).content.decode()
    assert "Only a board meeting or executive session" not in page
    assert 'data-testid="live-forward"' not in page and 'data-testid="live-phase"' not in page
    if kind != "committee":
        assert 'data-testid="live-owners-quorum"' in page
        assert 'data-testid="live-meeting-votes"' in page


def test_the_board_votes_on_no_motion_at_an_owners_meeting(live_w):
    b = live_w["board"]
    m = _owners_meeting(b[0])
    chair = _client(b[0])
    _post(chair, m, "start")
    item = agenda.meeting_items(m)[1]
    _post(chair, m, "item", item=item.pk)
    with pytest.raises(live_meeting.LiveMeetingError, match="owners vote"):
        live_chair.make_motion(m, "Resolved, that ...", actor=b[0])
    with pytest.raises(live_meeting.LiveMeetingError, match="owners vote"):
        live_meeting.open_vote(m, actor=b[0])
    with pytest.raises(live_meeting.LiveMeetingError, match="executive session"):
        live_meeting.set_phase(m, executive=True, actor=b[0])
    with pytest.raises(live_meeting.LiveMeetingError, match="owners vote"):
        live_chair.add_from_floor(m, title="Pool", motion="Resolved, that ...", actor=b[0])
    # An item from the floor with no motion is fine, and "Done" handles an item.
    live_chair.add_from_floor(m, title="Open forum", actor=b[0])
    assert _post(chair, m, "no_action").status_code == 302
    assert AuditEvent.objects.filter(action="meeting.item_no_action").count() == 1


def test_owners_and_the_manager_still_get_no_live_page(live_w):
    m = _owners_meeting(live_w["board"][0])
    assert _client(live_w["owner"]).get(reverse("meeting_live", args=[m.pk])).status_code == 404
    assert _post(_client(live_w["owner"]), m, "start").status_code == 404
    assert _post(_client(live_w["manager"]), m, "start").status_code == 403
    assert live_meeting.live_of(m) is None


# --- Word it as a motion -------------------------------------------------------------------------


def test_a_topic_comes_back_as_a_motion_with_names_out_and_amounts_kept(live_w):
    b = live_w["board"]
    from community.models import Person
    from core.scoping import system_access

    name = "Bramblewood"
    with system_access("test"):
        Person.objects.filter(user=b[1]).update(display_name=f"Quill {name}")
    topic = f"to pay $2,500 for snow removal by January 15, 2027 as {name} asked"
    with (
        mock.patch("core.ai_usage.usable", return_value=True),
        mock.patch(
            "core.ai.word_motion",
            side_effect=lambda t: f"Resolved, that the Board of Directors agrees {t}.",
        ) as ai,
    ):
        r = _client(b[0]).post(reverse("word_motion"), {"text": topic})
    assert r.status_code == 200 and r.json()["ok"]
    motion = r.json()["motion"]
    assert motion.startswith("Resolved, that the Board of Directors")
    assert "$2,500" in motion and "January 15, 2027" in motion
    sent = ai.call_args.args[0]
    assert "$2,500" not in sent and "KEPT" in sent  # amounts never go to the AI either
    assert name not in sent
    event = AuditEvent.objects.get(action="meeting.motion_worded")
    assert set(event.metadata) == {"topic_chars", "motion_chars"}


def test_word_motion_is_the_boards_and_needs_the_ai(live_w):
    with mock.patch("core.ai_usage.usable", return_value=True):
        assert (
            _client(live_w["owner"]).post(reverse("word_motion"), {"text": "x"}).status_code == 403
        )
        assert (
            _client(live_w["manager"]).post(reverse("word_motion"), {"text": "x"}).status_code
            == 403
        )
        r = _client(live_w["board"][0]).post(reverse("word_motion"), {"text": "  "})
        assert r.status_code == 400 and "Type the topic" in r.json()["error"]
        r = _client(live_w["board"][0]).post(reverse("word_motion"), {"text": "x" * 1001})
        assert r.status_code == 400
    with mock.patch("core.ai_usage.usable", return_value=False):
        r = _client(live_w["board"][0]).post(reverse("word_motion"), {"text": "Fix the sign"})
        assert r.status_code == 400 and "isn't available" in r.json()["error"]
    assert _client(live_w["board"][0]).get(reverse("word_motion")).status_code == 405
    assert not AuditEvent.objects.filter(action="meeting.motion_worded").exists()


def test_an_endless_topic_is_refused_before_anything_reads_it(live_w):
    """Catch-up part 24: the length is checked first, not only once the text was cleaned."""
    with (
        mock.patch("community.assistant.without_contacts") as reader,
        pytest.raises(motion_words.MotionWordsError, match="Keep it under"),
    ):
        motion_words.word("roof " + " " * 200_000, actor=live_w["board"][0])
    reader.assert_not_called()


def test_the_button_shows_only_while_the_ai_can_be_used(live_w):
    from governance.models import AgendaItem

    b = live_w["board"]
    item = agenda.add_item(title="Snow removal", kind="other", actor=b[0])
    url = reverse("agenda_item", args=[item.pk])
    with mock.patch("core.ai_usage.usable", return_value=True):
        assert 'data-testid="draft-motion-motion"' in _client(b[0]).get(url).content.decode()
    with mock.patch("core.ai_usage.usable", return_value=False):
        assert 'data-testid="draft-motion-motion"' not in _client(b[0]).get(url).content.decode()
    assert AgendaItem.objects.unscoped("test").filter(pk=item.pk).exists()


def test_kept_values_are_put_back_longest_key_first():
    text, kept = motion_words._protect("pay $5 and $6 and $7 and $8 and $9 and $10 " * 2)
    assert len(kept) == 12 and "$" not in text
    assert motion_words._restore(text, kept).count("$10") == 2


# --- Moved and reworded: plain on the owners' page, booklet and ballot (owner 2026-12-21) ------

_MOVE = {
    "kind": "move",
    "document": "declaration",
    "section": "6.3",
    "current_text": "Trash containers shall be kept in the garage at all times.",
    "moves_to_section": "9.4",
    "reason": "A day-to-day rule.",
    "impact": "Containers may stay beside the house.",
    "special_matter": "no",
}


def _booklet_text(ballot, *, color=True) -> str:
    from core.tests.pdftext import pdf_text
    from governance import amendment_booklet

    return " ".join(pdf_text(amendment_booklet.pdf_bytes(ballot, color=color)).split())


def test_a_moved_and_reworded_section_says_so_everywhere(amend_w, client):
    from governance import paper_voting

    reworded = dict(
        _MOVE,
        proposed_text="Trash and recycling containers shall be kept out of view from the street.",
    )
    ballot = _ballot(amend_w, reworded)
    a = Amendment.objects.get(ballot=ballot)
    assert a.reworded and a.kind_title == "Move to the other document and reword"
    client.force_login(amend_w["board"])
    page = client.get(reverse("amendment_ballot", args=[ballot.pk])).content.decode()
    assert 'data-testid="amend-moved-reworded"' in page and 'data-testid="redline"' in page
    assert "Moved and reworded" in page
    for color in (True, False):
        booklet = _booklet_text(ballot, color=color)
        assert "Moved and reworded" in booklet and "THE CHANGE" in booklet
        assert "Declaration § 6.3 to Bylaws § 9.4" in booklet
    assert re.search(r"\[[a-z ]+\]", _booklet_text(ballot, color=False))
    _, letter = paper_voting.amendment_letter_text(ballot)
    assert "Declaration § 6.3: Move to the other document and reword" in letter


def test_a_move_word_for_word_says_its_wording_does_not_change(amend_w, client):
    ballot = _ballot(amend_w, dict(_MOVE))
    a = Amendment.objects.get(ballot=ballot)
    assert not a.reworded and a.kind_title == "Move to the other document"
    client.force_login(amend_w["board"])
    page = client.get(reverse("amendment_ballot", args=[ballot.pk])).content.decode()
    assert 'data-testid="amend-moved-same"' in page
    assert 'data-testid="amend-moved-reworded"' not in page
    booklet = _booklet_text(ballot)
    assert "Moved word for word" in booklet and "THE CHANGE" not in booklet


def test_marked_changes_keep_the_spaces_between_words():
    from governance import redline

    before, after = "Trash kept in the garage", "Trash and recycling kept out of view"
    assert (
        redline.plain(before, after)
        == "Trash {and recycling} kept [in] {out} [the] {of} [garage] {view}"
    )
    assert "Trash <ins" in str(redline.html(before, after))


# --- The easier booklet and voting page (owner 2026-12-21) ----------------------------------


def test_the_booklet_has_a_cover_one_amendment_per_page_and_the_one_line(amend_w):
    import io

    from pypdf import PdfReader

    from governance import amendment_booklet

    ballot = _ballot(
        amend_w,
        _change(summary="Two more seats on the board."),
        dict(_MOVE, proposed_text="Trash shall be kept out of view."),
    )
    data = amendment_booklet.pdf_bytes(ballot)
    pages = PdfReader(io.BytesIO(data)).pages
    assert len(pages) == 3  # the cover, then one page each
    cover = " ".join(pages[0].extract_text().split())
    assert "At a glance" in cover and "Two more seats on the board." in cover
    assert "How to read the changes" in cover and "Red, crossed-out words" in cover
    assert "Two more seats on the board." in pages[1].extract_text()
    assert "Moved and reworded" in pages[2].extract_text()
    # The print edition never relies on color: brackets and a black-only key.
    text = _booklet_text(ballot, color=False)
    assert "[Words in square brackets] are taken out" in text and "Red," not in text
    raw = amendment_booklet.pages(ballot, color=False)
    assert not any(op.endswith(" rg") and op != "0.000 0.000 0.000 rg" for pg in raw for op in pg)


def test_the_booklet_download_is_for_those_who_can_see_the_ballot(amend_w, client):
    ballot = _ballot(amend_w)
    url = reverse("amendment_booklet", args=[ballot.pk])
    client.force_login(amend_w["board"])
    r = client.get(url)
    assert r.status_code == 200 and r["Content-Type"] == "application/pdf"
    assert r["Cache-Control"] == "private, no-store"
    client.force_login(amend_w["owners"][0])
    assert client.get(url).status_code == 404  # a draft is the board's


def test_the_voting_page_reads_like_the_booklet(amend_w, client):
    ballot = _ballot(amend_w, _change(summary="Two more seats on the board."))
    client.force_login(amend_w["board"])
    page = client.get(reverse("amendment_ballot", args=[ballot.pk])).content.decode()
    assert 'data-testid="at-a-glance"' in page and "Two more seats on the board." in page
    assert 'data-testid="booklet-download"' in page
    assert "What it means for you" in page and 'data-testid="amend-brief"' in page


# --- Review fixes (stand-in review, 2026-12-21) ------------------------------------------------


@pytest.mark.parametrize(
    "typed",
    [
        "610-555-2019",
        "610  555  2019",
        "610 \t555\u00a0 2019",
        "610  555 \n 2019",
        "610-555-\n2019",
        "610 - 555 - 2019",
        "610 \u2013 555 \u2013 2019",
    ],
    ids=[
        "dashes",
        "two_spaces",
        "tabs",
        "line_break",
        "dash_and_break",
        "spaced_dashes",
        "en_dashes",
    ],
)
def test_a_phone_number_ending_like_a_year_never_reaches_the_ai(live_w, typed):
    b = live_w["board"]
    with (
        mock.patch("core.ai_usage.usable", return_value=True),
        mock.patch("core.ai.word_motion", side_effect=lambda t: f"Resolved, {t}.") as ai,
    ):
        motion = motion_words.word(
            f"reimburse the fence, call {typed} or (484) 555-1987 by March 2027",
            actor=b[0],
        )
    sent = ai.call_args.args[0]
    assert not any(part in sent for part in ("610", "2019", "1987", "555"))
    assert "2019" not in motion and "March 2027" in motion  # release review BUG-001


def test_a_house_number_before_a_street_is_not_kept_as_a_year():
    protected, kept = motion_words._protect("repair at 1984 Hillcrest Road for $2,400 in 2027")
    assert "1984 Hillcrest Road" in protected
    assert sorted(kept.values()) == ["$2,400", "2027"]
    # A year the words around say is a year is kept (review SIR-511).
    for topic in ("Adopt the 2027 Oak Creek Farms budget", "Approve the 2027 road paving"):
        protected, kept = motion_words._protect(topic)
        assert list(kept.values()) == ["2027"] and "2027" not in protected
    # Everyday words before an address never make its number a year (review SIR-516).
    for topic in (
        "Approve the 1984 Hillcrest Road fence application",
        "Send the notice to the 2011 Lakeview Drive owner",
        "Send the violation notice to 1984 Hillcrest Road",
        "Waive the late fee for 2011 Lakeview Drive",
        "Fine the owner of 1984 Hillcrest Road",
        "Letter from 1999 Oak Lane owner",
    ):
        protected, kept = motion_words._protect(topic)
        assert kept == {}, topic
    protected, kept = motion_words._protect("Raise the dues in 2027")
    assert list(kept.values()) == ["2027"]
    # The community's own name after a year is never an address, in any case (review SIR-520).
    for topic in (
        "Adopt the 2027 Oak Creek Farms Budget",
        "Hold the 2027 Oak Creek Farms Annual Meeting",
        "Approve the budget for 2027 Oak Creek Farms",
        "Adopt the 2027 Oak Creek Farms.",
    ):
        protected, kept = motion_words._protect(topic)
        assert list(kept.values()) == ["2027"], topic


def test_the_booklet_keeps_paragraphs_and_wraps_a_long_heading(amend_w):
    from governance import amendment_booklet

    long_heading = "Changes to the timing, notice and quorum of the annual meeting " * 3
    ballot = _ballot(
        amend_w,
        _change(
            heading=long_heading.strip()[:200],
            current_text="(a) First clause.\n(b) Second clause.",
            proposed_text="(a) First clause.\n(b) Second clause, amended.",
        ),
    )
    p = amendment_booklet._Pages(True, "t")
    lines = p.wrap(amendment_booklet._plain("(a) One.\n(b) Two."), 10, 300)
    assert [" ".join(s.text for s in line) for line in lines] == ["(a) One.", "(b) Two."]
    # The print edition keeps a struck clause on its own line (review SIR-505).
    printed = amendment_booklet._Pages(False, "t")
    runs = amendment_booklet._redline("(a) One.\n(b) Two.\n(c) Three.", "(a) One.\n(c) Three.")
    text = [" ".join(s.text for s in line) for line in printed.wrap(runs, 10, 400)]
    assert "(c) Three." in text and not any("] (c)" in line for line in text)
    long_word = p.wrap([("https://example.org/" + "x" * 200, "n")], 10, 100)
    assert len(long_word) > 1
    for page in amendment_booklet.pages(ballot, color=True):
        for op in page:
            if op.endswith(" Td"):
                x = float(op.split()[0])
                assert 0 <= x <= amendment_booklet.W


def test_an_owners_meeting_tables_nothing_and_its_minutes_name_it(live_w):
    from governance import live_minutes

    b = live_w["board"]
    m = _owners_meeting(b[0])
    chair = _client(b[0])
    _post(chair, m, "start")
    item = agenda.meeting_items(m)[1]
    _post(chair, m, "item", item=item.pk)
    with pytest.raises(live_meeting.LiveMeetingError, match="Only a board meeting tables"):
        live_chair.table(m, actor=b[0])
    open_text, _private = live_minutes.assemble_texts(m)
    first = open_text.splitlines()[0]
    assert first.startswith(f"Minutes of the {m.get_kind_display().lower()}")
    assert "Owners' quorum:" in open_text and "serving board members present" not in open_text


def test_a_committee_meetings_minutes_carry_no_board_quorum(live_w):
    from governance import live_minutes

    b = live_w["board"]
    m = _owners_meeting(b[0], kind="committee")
    _post(_client(b[0]), m, "start")
    open_text, _private = live_minutes.assemble_texts(m)
    assert open_text.splitlines()[0].startswith("Minutes of the committee meeting")
    assert "Quorum" not in open_text and "(board)" not in open_text
    # Someone who joined by the link is present in the minutes (review SIR-518).
    from governance import attendance_log

    assert attendance_log.join_by_link(m, where="room", actor=b[1]) is not None
    open_text, _private = live_minutes.assemble_texts(m)
    present = next(line for line in open_text.splitlines() if line.startswith("Present: "))
    assert b[1].person.display_name in present and "in the room, " in present


def test_an_owners_meetings_minutes_list_owners_who_joined_by_the_link(live_w):
    from governance import attendance_log, live_minutes

    b = live_w["board"]
    m = _owners_meeting(b[0])
    _post(_client(b[0]), m, "start")
    owner = live_w["owner"]
    assert attendance_log.join_by_link(m, where="room", actor=owner) is not None
    open_text, _private = live_minutes.assemble_texts(m)
    also = next(line for line in open_text.splitlines() if line.startswith("Also present: "))
    assert owner.person.display_name in also  # release review SIR-503
