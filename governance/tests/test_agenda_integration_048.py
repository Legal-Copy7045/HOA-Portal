"""Board agenda integration (0.48.0, D124): one executive-session line on
every published meeting whether or not there was private business; written
consents sign with the e-signature check (a passkey or authenticator app);
the conflict-of-interest calendar topic opens an e-signature envelope; the
governing-documents reader is told the allowed choices of a choice rule."""

from __future__ import annotations

import datetime
import time

import pytest
import time_machine

from core import fresh_mfa
from documents import esign
from documents import services as documents
from documents.models import SignatureEnvelope
from documents.tests.test_esign import real_pdf
from governance import agenda, govcal
from governance.models import AgendaItem
from governance.tests.test_board_agenda import _meeting, board  # noqa: F401

pytestmark = pytest.mark.django_db


def test_the_same_executive_line_with_or_without_private_items(board):  # noqa: F811
    secret = _meeting(board[0], days=9)
    plain = _meeting(board[0])
    # Since the catch-up (BUG-006) the later meeting takes the earlier one's minutes as item
    # 2; this compares only the executive lines, so that item is taken off again.
    AgendaItem.objects.unscoped("test").filter(meeting=secret, kind=agenda.MINUTES_KIND).delete()
    agenda.add_item(title="Pool opening date", meeting=plain, actor=board[0])
    agenda.add_item(title="Pool opening date", meeting=secret, actor=board[0])
    agenda.add_item(
        title="A personnel matter",
        meeting=secret,
        private=True,
        private_topic="personnel",
        actor=board[0],
    )
    a, b = agenda.publication_content(plain), agenda.publication_content(secret)
    assert a["executive_session"] is b["executive_session"] is True
    assert a["executive_line"] == b["executive_line"] == agenda.EXECUTIVE_LINE
    assert agenda.owner_agenda(plain)["executive"] == agenda.owner_agenda(secret)["executive"]
    assert agenda.packet_agenda_lines(plain, board=False) == agenda.packet_agenda_lines(
        secret, board=False
    )
    assert "A personnel matter" not in str(b["items"])


def test_consents_sign_with_the_esignature_check(rf, board):  # noqa: F811
    request = rf.post("/")
    request.user = board[0]
    request.session = {}
    assert agenda.SIGNING_CHECK(request) is False
    request.session[fresh_mfa.SESSION_KEY] = [{"method": "mfa", "type": "totp", "at": time.time()}]
    assert esign.signing_method(request) == "authenticator"
    assert agenda.SIGNING_CHECK(request) is True
    # An emailed code never counts (D93).
    request.session[fresh_mfa.SESSION_KEY] = [{"method": "code", "type": "", "at": time.time()}]
    assert agenda.SIGNING_CHECK(request) is False


def test_the_conflict_of_interest_topic_opens_an_envelope(board):  # noqa: F811
    day = datetime.datetime(2027, 1, 10, 15, tzinfo=datetime.UTC)
    with time_machine.travel(day, tick=False):
        doc = documents.create_document(
            title="Conflict-of-interest policy",
            category="policies",
            visibility="board",
            file=real_pdf(),
            actor=board[0],
        )
        esign.add_standing(document=doc, kind="coi", actor=board[0])
        govcal.sync()
    item = AgendaItem.objects.unscoped("t").get(source_key="govcal:conflict_of_interest")
    envelope = SignatureEnvelope.objects.get(kind="coi")
    assert item.link_url.endswith(f"/signatures/{envelope.pk}/")
    assert "sign electronically" in item.description
    assert envelope.slots.unscoped("test").count() == 3  # every serving board member


def test_the_topic_names_members_the_envelope_could_not_reach(board):  # noqa: F811
    """Aikido #42 (owner 2026-12-16: send it and flag who is missing)."""
    from community.models import BoardSeat, SeatType
    from community.tests.factories import PersonFactory
    from core.scoping import system_access

    day = datetime.datetime(2027, 1, 10, 15, tzinfo=datetime.UTC)
    with system_access("t"):
        BoardSeat.objects.create(
            person=PersonFactory(display_name="Nolan Nologin"),
            seat_type=SeatType.OWNER_ELECTED,
            term_start=datetime.date(2026, 6, 1),
        )
    with time_machine.travel(day, tick=False):
        doc = documents.create_document(
            title="Conflict-of-interest policy",
            category="policies",
            visibility="board",
            file=real_pdf(),
            actor=board[0],
        )
        esign.add_standing(document=doc, kind="coi", actor=board[0])
        govcal.sync()
    item = AgendaItem.objects.unscoped("t").get(source_key="govcal:conflict_of_interest")
    assert "Not sent to: Nolan Nologin (no login)." in item.description
    assert "every board member" not in item.description


def test_without_a_policy_the_topic_says_how(board):  # noqa: F811
    with time_machine.travel(datetime.datetime(2027, 1, 10, 15, tzinfo=datetime.UTC)):
        govcal.sync()
    item = AgendaItem.objects.unscoped("t").get(source_key="govcal:conflict_of_interest")
    assert "standing acknowledgments" in item.description
    assert not SignatureEnvelope.objects.exists()


def test_the_reader_is_told_the_allowed_choices():
    from community import docread

    rows = {r["key"]: r for r in docread.catalogue()}
    allowed = rows["board.action_without_meeting"]["allowed"]
    assert allowed.startswith("exactly one of these keys") and "unanimous" in allowed
    assert "majority" in allowed
    many = rows["board.open_meeting_items"]["allowed"]
    assert "one or more of these keys" in many and "budget" in many
