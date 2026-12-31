"""Claude reads Sends and deliveries and the Activity log (D-CONNECTOR, owner 2026-12-30): what
each page shows this board member and no more, with owners as their home and no word of who
voted. All data is fictional."""

from __future__ import annotations

import datetime
import json
import re

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from accounts import connector_activity, connector_tools
from accounts.tests.test_connector_names import _call, _named
from audit.models import AuditEvent
from audit.services import record_event
from comms import sends
from community.models import Role
from community.tests.factories import LotFactory, make_member

pytestmark = pytest.mark.django_db
BASE = "https://portal.example.test"
ADDRESS = "m***@example.com"


@pytest.fixture(autouse=True)
def site(settings):
    settings.PORTAL_BASE_URL = BASE


@pytest.fixture
def board():
    return _named(make_member(board=True), "Avery Quillfeather")


@pytest.fixture
def owner():
    lot = LotFactory(number=117, street_address="165 Imaginary Orchard Way")
    return _named(make_member(lots=[lot]), "Morgan Reyes", "Morgan Alexandra Reyes")


def _send(**kw):
    given = {
        "channel": "email",
        "at": timezone.now(),
        "what": "Notice",
        "about": "",
        "to": "One recipient",
        "by": "The portal (background task)",
        "service": "SMTP2Go",
        "reference": "1abcDE-000001-zz",
        "state": sends.CONFIRMED,
        "label": "Delivered",
    }
    return sends.Send(**{**given, **kw})


@pytest.fixture
def sent(monkeypatch):
    rows = []
    monkeypatch.setattr(sends, "all_sends", lambda first, last, now=None: list(rows))
    return rows


# --- Who may read them --------------------------------------------------------------------------


@pytest.mark.parametrize("name", ("messages_sent", "activity"))
def test_only_a_board_member_reads_them(board, name):
    for person in (
        make_member(lots=[LotFactory(number=1)]),
        make_member(roles=[Role.AUDITOR]),
        make_member(roles=[Role.MANAGER]),
        make_member(roles=[Role.SYSADMIN]),
    ):
        with pytest.raises(connector_tools.ToolError):
            _call(person, name)
    assert _call(board, name)["page"].startswith(BASE)


@pytest.mark.parametrize("name", ("messages_sent", "activity"))
def test_wrong_arguments_are_refused(board, name):
    for bad in (
        {"days": 0},
        {"days": 31},
        {"to": "tomorrow"},
        {"to": 5},
        {"start": -1},
        {"about": 5},
        {"about": "x" * 101},
        {"who": "Morgan"},
    ):
        with pytest.raises(connector_tools.ToolError):
            _call(board, name, **bad)


@pytest.mark.parametrize("name", ("messages_sent", "activity"))
def test_the_days_read_are_the_days_the_link_opens(board, name):
    out = _call(board, name, to="2026-03-10", days=3)
    assert (out["from"], out["to"]) == ("2026-03-08", "2026-03-10")
    assert out["page"].endswith("?from=2026-03-08&to=2026-03-10")
    today = timezone.localdate().isoformat()
    assert _call(board, name, to="2999-01-01")["to"] == today
    assert _call(board, name, to="0001-01-01")["items"] == []


# --- Emails and letters -------------------------------------------------------------------------


def test_an_email_gives_its_home_status_and_reference(board, owner, sent):
    sent.append(
        _send(
            subject="Violation notice for Morgan Reyes, 165 Imaginary Orchard Way",
            recipients=[{"name": "Morgan Reyes", "address": ADDRESS}],
            by="Avery Quillfeather (avery@example.com)",
            state=sends.FAILED,
            label="Not delivered: the service reported a bounce",
            reference="<0102-abc.7@mail.example.com>",
        )
    )
    out = _call(board, "messages_sent")
    row = out["items"][0]
    assert row["to"] == ["Lot 117"] and row["needs_a_look"] and out["need_a_look"] == 1
    assert row["status"] == "Not delivered: the service reported a bounce"
    assert row["reference"] == "0102-abc.7" and row["sent_by"].startswith("a board member")
    text = json.dumps(out)
    for hidden in ("Morgan", "Reyes", "Orchard", "example.com", "Avery"):
        assert hidden not in text
    assert "Violation notice for Lot 117" in row["subject"]


def test_a_name_the_register_does_not_know_is_not_shown(board, sent):
    sent.append(_send(to="Zebulon Farthing"))
    sent.append(_send(recipients=[{"name": "", "address": ADDRESS}]))
    sent.append(_send(to="3 recipients"))
    rows = _call(board, "messages_sent")["items"]
    assert [r["to"] for r in rows] == [
        ["someone on record"],
        ["someone not in People"],
        ["3 recipients"],
    ]


def test_a_letter_names_its_home_by_lot(board, owner, sent):
    sent.append(_send(channel="mail", to="165 Imaginary Orchard Way", what="Letter"))
    row = _call(board, "messages_sent")["items"][0]
    assert row["by"] == "letter" and row["to"] == ["Lot 117"]


ONLY_VOTERS_GET = [
    ("vote_cast:1", ""),
    ("vote_reminder:1", "A reminder"),
    ("", "[Lakeview] Your ballot as recorded: Fences"),
    ("", "[Lakeview] Your home has voted in Fences"),
    ("", "[Lakeview] Your review of Hillcrest Mowing was approved"),
    ("", "[Lakeview] A photo on your review was declined"),
    ("", "[Lakeview] Morgan Reyes withdrew from the election"),
    ("", "[Lakeview] Vote by March 3: Fences"),
    ("", "[Lakeview] Nominations now close March 3"),
    ("", "[Lakeview] Morgan Reyes accepted your nomination"),
    ("", "[Lakeview] You've been nominated for the board of Lakeview"),
]


def test_mail_only_voters_get_never_says_which_home(board, owner, sent):
    for key, subject in ONLY_VOTERS_GET:
        sent.append(
            _send(
                about="Ballot received",
                about_key=key,
                subject=subject,
                by="Morgan Reyes",  # sent by the voter's own ballot
                to="Morgan Reyes",
                recipients=[{"name": "Morgan Reyes", "address": ADDRESS}],
            )
        )
    out = _call(board, "messages_sent")
    assert len(out["items"]) == len(ONLY_VOTERS_GET)
    for row in out["items"]:
        assert row["to"] == ["an owner"] and row["sent_by"] == connector_activity.PRIVATE
        assert "117" not in json.dumps(row)
    assert _call(board, "messages_sent", about="lot 117")["total"] == 0


def test_ordinary_mail_keeps_its_home(board, owner, sent):
    for subject in (
        "Hillcrest Mowing sent in its vendor form for your review",
        "New survey: Candidate forum and ballot box colors",
        "Voting is open: Fences",
        "Architectural request #1: neighbor objection",
    ):
        to = [{"name": "Morgan Reyes", "address": ADDRESS}]
        sent.append(_send(subject=subject, recipients=to))
    assert [r["to"] for r in _call(board, "messages_sent")["items"]] == [["Lot 117"]] * 4


def test_a_home_is_found_by_its_whole_number(board, sent):
    for number in (1, 12, 112):
        sent.append(_send(channel="mail", to=f"Lot {number}", about="Request #12"))
    for about, homes in (("lot 1", ["Lot 1"]), ("Lot 12 request", ["Lot 12"]), ("lot 3", [])):
        rows = _call(board, "messages_sent", about=about)["items"]
        assert [r["to"][0] for r in rows] == homes
    assert _call(board, "messages_sent", about="request (12")["total"] == 0
    assert _call(board, "messages_sent", about="12")["total"] == 3


def test_what_the_page_withholds_stays_withheld_and_is_never_found(board, sent, monkeypatch):
    def withhold(user, rows):
        assert user == board
        for r in rows:
            sends._clear(r, sends.RECUSED_WORDS)
        return rows

    monkeypatch.setattr(sends, "withhold", withhold)
    sent.append(_send(subject="Fence at Lot 12", to="Lot 12"))
    row = _call(board, "messages_sent")["items"][0]
    assert row["about"] == sends.RECUSED_WORDS
    assert row["to"] == [] and row["subject"] == row["reference"] == row["sent_by"] == ""
    assert _call(board, "messages_sent", about="fence")["total"] == 0


def test_searching_a_name_does_not_tell_whose_home_it_is(board, owner, sent):
    sent.append(_send(recipients=[{"name": "Morgan Reyes", "address": ADDRESS}]))
    assert _call(board, "messages_sent", about="Morgan")["total"] == 0
    assert _call(board, "messages_sent", about="lot 117")["total"] == 1


def test_only_the_problems_and_the_next_fifty(board, sent):
    sent += [_send(subject=f"Letter {n}") for n in range(60)]
    sent.append(_send(state=sends.UNCONFIRMED, label="Not confirmed by SMTP2Go", subject="Late"))
    first = _call(board, "messages_sent")
    assert (first["shown"], first["total"], first["next_start"]) == (50, 61, 50)
    rest = _call(board, "messages_sent", start=50)
    assert (rest["shown"], rest["next_start"]) == (11, None)
    late = _call(board, "messages_sent", problems_only=True)["items"]
    assert [r["subject"] for r in late] == ["Late"]


def test_many_recipients_are_counted_not_listed(board, sent):
    people = []
    for n in range(1, 26):
        _named(make_member(lots=[LotFactory(number=n)]), f"Zelda{chr(96 + n)}x Fernwhistle{n}")
        people.append({"name": f"Zelda{chr(96 + n)}x Fernwhistle{n}", "address": ADDRESS})
    sent.append(_send(recipients=people))
    out = _call(board, "messages_sent")
    row = out["items"][0]
    assert len(row["to"]) == 20 and row["to_more"] == 5
    assert "Zelda" not in json.dumps(out) and "Fernwhistle" not in json.dumps(out)


# --- The activity log -----------------------------------------------------------------------------


def _event(action, actor=None, target=None, metadata=None, **kw):
    """One row as the portal records it, whatever the action's own list of details is."""
    return AuditEvent.objects.create(
        action=action,
        actor=actor,
        actor_type="user" if actor else kw.pop("actor_type", "system"),
        channel=kw.pop("channel", "web" if actor else "worker"),
        target_type=target._meta.label_lower if target else "",
        target_id=str(target.pk) if target else "",
        metadata=metadata or {},
        **kw,
    )


def _items(user, **arguments):
    return _call(user, "activity", **arguments)["items"]


def test_a_board_member_is_named_for_board_work_and_only_then(board):
    other = _named(make_member(board=True), "Thaddeus Okonkwo")
    _event("feature.switched", other, metadata={"feature": "newsletter", "on": True})
    _event("request.submitted", other)
    asked, switched = _items(board, days=1, about="")[:2]
    assert switched["who"] == "Thaddeus Okonkwo"
    assert switched["details"] == {"feature": "newsletter", "on": True}
    assert asked["who"] == "a board member"


def test_you_the_portal_and_a_server_command(board):
    _event("feature.switched", board)
    _event("system.host_alert")
    _event("sysadmin.breakglass", channel="cli")
    _event("auth.login_failed", actor_type="anonymous", channel="web", outcome="failure")
    who = [r["who"] for r in _items(board)[:4]]
    assert who == [
        "nobody signed in",
        "a server command",
        "the portal (background task)",
        "you",
    ]
    assert _items(board, failed_only=True)[0]["action"] == "auth.login_failed"


def test_an_owner_is_their_home_wherever_the_row_names_them(board, owner):
    from community.models import Lot

    lot = Lot.objects.unscoped("test").get(number=117)
    _event("profile.updated", owner, target=owner.person)
    _event(
        "invite.created",
        board,
        target=lot,
        metadata={
            "lot_id": lot.pk,
            "person_id": owner.person.pk,
            "user_id": owner.pk,
            "why": "Morgan Reyes asked, m.reyes@example.com, 717-555-0142",
            "email_hash": "f00d",
        },
    )
    out = _call(board, "activity")
    invited, updated = out["items"][:2]
    assert updated["who"] == updated["record"] == "Lot 117"
    assert invited["record"] == "Lot 117"
    assert invited["details"] == {
        "home": "Lot 117",
        "person": "Lot 117",
        "user": "Lot 117",
        "why": "Lot 117 asked, [hidden], [phone]",
    }
    text = json.dumps(out)
    for hidden in ("Morgan", "Reyes", "f00d", "Orchard"):
        assert hidden not in text


def test_who_answered_is_never_told(board, owner):
    actions = sorted(connector_activity.SECRET_ACTIONS | {"sysadmin.request"})
    details = {"person_id": owner.person.pk, "choice": "against", "view": "amendment_cast"}
    for action in actions:
        _event(action, owner, target=owner.person, metadata=details)
    rows = _items(board)[: len(actions)]
    assert sorted(r["action"] for r in rows) == actions
    for row in rows:
        assert set(row) == {"at", "area", "action", "outcome", "who"}
        assert row["who"] == connector_activity.PRIVATE


def test_a_real_ballot_leaves_no_home_in_either_log(board, owner, sent):
    """Recorded as the portal does, with the audit log's own rules."""
    from community.models import Lot

    lot = Lot.objects.unscoped("test").get(number=117)
    record_event("vote.ballot_cast", actor=owner, metadata={"lot_id": lot.pk, "by_proxy": False})
    assert "117" not in json.dumps(_items(board, about="ballot cast"))


def test_what_the_board_did_with_a_vote_is_told(board):
    other = _named(make_member(board=True), "Thaddeus Okonkwo")
    for action in ("vote.deadline_extended", "survey.closed", "vendor_review.decided"):
        _event(action, other)
        assert _items(board)[0]["who"] == "Thaddeus Okonkwo"


def test_a_sysadmins_other_pages_are_told(board):
    for view in ("features", "system_update_review", "sysadmin_nominate"):
        _event("sysadmin.request", board, metadata={"view": view, "method": "POST"})
        assert _items(board)[0]["details"] == {"view": view, "method": "POST"}


def test_every_page_an_owner_answers_on_is_secret():
    """A new page of votes, elections, amendments, surveys or vendor reviews is sorted here."""
    from django.urls import get_resolver

    pages = {n for n in get_resolver().reverse_dict if isinstance(n, str)}
    area = re.compile(r"^(vot|ballot|amendment|election|nomination|proxy|survey|vendor_review)")
    boards_own = {
        "amendment_add", "amendment_as_amended", "amendment_ballot_edit", "amendment_booklet",
        "amendment_certify", "amendment_edit", "amendment_instrument", "amendment_new",
        "amendment_open", "amendment_paper_file", "amendment_paper_scan", "amendment_recorded",
        "amendment_remove", "amendment_sections", "amendment_signed", "amendment_teller",
        "election_document_file", "election_documents", "election_who_voted_csv",
        "survey_document_file", "survey_documents", "survey_export", "survey_question_action",
        "survey_results", "vendor_review_decide", "vendor_review_merge",
        "vendor_review_merge_undo", "vendor_review_moderation", "vendor_review_photo_decide",
        "vendor_review_suggest", "vendor_review_trade", "vendor_review_vendor",
        "vendor_review_vendor_edit", "vendor_reviews", "vote_certify", "vote_document_file",
        "vote_documents", "vote_reviewer", "vote_who_voted_csv", "voting_manage",
    }  # fmt: skip
    found = {n for n in pages if area.match(n)}
    assert {n for n in found if not connector_activity._ANSWER_PAGES.search(n)} == boards_own


def test_a_topic_asked_for_as_an_owner_names_nobody(board):
    other = _named(make_member(board=True), "Thaddeus Okonkwo")
    _event("agenda.topic_requested", other)
    assert _items(board)[0]["who"] == "a board member"


def test_a_name_never_stands_beside_the_home(board):
    lot = LotFactory(number=44)
    other = _named(make_member(board=True, lots=[lot]), "Thaddeus Okonkwo")
    _event("seat.proposed", board, metadata={"person_id": other.person.pk})
    assert _items(board)[0]["details"] == {"person": "Thaddeus Okonkwo"}
    _event("welcome.letter_sent", board, metadata={"person_id": other.person.pk, "lot_id": lot.pk})
    assert _items(board)[0]["details"] == {"person": "a board member", "home": "Lot 44"}


def test_several_people_in_one_detail(board, owner):
    second = _named(make_member(lots=[LotFactory(number=118)]), "Zebulon Farthing")
    two = f"{owner.person.pk},{second.person.pk}"
    record_event("invite.letters_printed", actor=board, metadata={"person_ids": two})
    assert _items(board)[0]["details"]["person"] == "Lot 117, Lot 118"
    _event("invite.letters_printed", board, metadata={"person_ids": ",".join(["1"] * 25)})
    assert _items(board)[0]["details"]["person"].endswith(" and 5 more")


def test_people_and_logins_under_other_names(board, owner):
    _event("login.suspended", board, metadata={"subject_id": owner.pk})
    assert _items(board)[0]["details"] == {"subject": "Lot 117"}


# --- Every action the portal can record is sorted -----------------------------------------------

# Areas where a board member's login also acts for their own home: never by name.
ALSO_FOR_A_HOME = frozenset(
    """account account_recovery arc assistant attachment audit auth chargeback collection
    committee comms contact coowner document esign event export followup inbox invite ledger list
    login lot mail_attachment mailpiece meeting mfa mfa_reset owner_setup ownership password
    pay_code payment_plan payments people person phone_signin policy preview profile push
    records_request reimbursement report request resale reservation signin
    signin_email sms sysadmin task thread transfer_flow usps violation volunteer
    work_order""".split()  # noqa: SIM905
)


def _actions() -> dict:
    """Every action there is: some modules register theirs only once they are loaded."""
    import importlib
    from pathlib import Path

    from django.conf import settings

    from audit.actions import ACTIONS

    base = Path(settings.BASE_DIR)
    for path in sorted(base.glob("*/*.py")) + sorted(base.glob("*/management/commands/*.py")):
        if "from audit import actions" in path.read_text(encoding="utf-8"):
            importlib.import_module(".".join(path.relative_to(base).with_suffix("").parts))
    of_tests = ("test.", "testflow.", "stages_testflow.")  # made by other tests in this process
    return {name: spec for name, spec in ACTIONS.items() if not name.startswith(of_tests)}


def test_every_area_is_board_work_or_also_a_homes():
    ACTIONS = _actions()
    areas = {name.partition(".")[0] for name in ACTIONS}
    unsorted = areas - connector_activity.BOARD_AREAS - ALSO_FOR_A_HOME
    assert unsorted == set(), "sort the new area"
    assert not connector_activity.BOARD_AREAS - areas, "not an area any more"
    assert not connector_activity.BOARD_AREAS & ALSO_FOR_A_HOME
    assert not connector_activity.SECRET_ACTIONS - set(ACTIONS)


def test_a_photo_on_a_review_does_not_tell_its_writer(board, owner):
    from community.models_vendor_reviews import ReviewPhoto

    _event("attachment.added", owner, metadata={"size": 3})
    photo = ReviewPhoto(pk=7)
    _event("attachment.added", owner, target=photo, metadata={"size": 3})
    hidden, told = _items(board)[:2]
    assert hidden["who"] == connector_activity.PRIVATE
    assert "record" not in hidden and "details" not in hidden
    assert told["who"] != connector_activity.PRIVATE


def test_an_action_that_records_an_answer_is_secret():
    ACTIONS = _actions()
    # The board's own recorded votes, which the minutes name, and settings, not opinions.
    boards_own = {
        "agenda.vote_signed",
        "meeting.vote_cast",
        "person.delivery_request_recorded",
        "person.delivery_request_decided",
        "account.rename_prompted",
        "community_guide.exported",
        "setup.scan_line_checked",
        "comms.held_mail_decided",
        # Told by lot number, as the board's own pages do.
        "arc.signoff_answered",
        "event.rsvp_answered",
    }
    answers = {
        name
        for name, spec in ACTIONS.items()
        if spec.metadata_fields & {"choice", "position", "answer", "answers", "by_proxy"}
    }
    assert not answers - boards_own - connector_activity.SECRET_ACTIONS
    cast = {n for n in ACTIONS if n.endswith((".ballot_cast", ".responded"))}
    assert not cast - connector_activity.SECRET_ACTIONS


def test_every_detail_that_can_point_at_a_person_is_known():
    ACTIONS = _actions()
    fields = {f for spec in ACTIONS.values() for f in spec.metadata_fields}
    words = ("person", "user", "voter", "buyer", "keeper", "subject_id", "assignee")
    for name in fields:
        if name.endswith(("_id", "_ids")) and any(w in name for w in words):
            assert connector_activity._kind(name), name


def test_a_row_the_page_withholds_keeps_its_time_and_action_only(board):
    """The page's own rule (``audit.views._withhold``): the reader's own matter."""
    from arc.models import ArcRequest

    lot = LotFactory(number=31)
    applicant = _named(make_member(board=True, lots=[lot]), "Thaddeus Okonkwo")
    request = ArcRequest.objects.create(
        lot=lot, applicant=applicant.person, title="Fence", state="in_review"
    )
    _event("arc.decided", board, target=request, metadata={"outcome": "approved"})
    row = _items(applicant)[0]
    assert set(row) == {"at", "area", "action", "outcome", "withheld"}
    assert "who" in _items(board)[0]


def test_claudes_own_look_ups_are_left_out_until_asked_for(board):
    _event("connector.call", board)
    _event("connector.call", board)
    _event("feature.switched", board)
    out = _call(board, "activity")
    assert out["claude_lookups_left_out"] == 2
    assert "connector.call" not in [r["action"] for r in out["items"]]
    assert _call(board, "activity", about="connector call")["total"] == 2
    assert _call(board, "activity", about="call")["claude_lookups_left_out"] == 2


def test_words_find_actions_by_name_or_area(board):
    _event("disbursement.approved", board)
    _event("feature.switched", board)
    assert [r["action"] for r in _items(board, about="disbursements")] == ["disbursement.approved"]
    assert [r["action"] for r in _items(board, about="feature switched")] == ["feature.switched"]
    assert _call(board, "activity", about="nothing like it")["total"] == 0


def test_secrets_in_a_detail_never_leave(board):
    _event("system.host_alert", metadata={"error": "password=" + "hunter9 at 10.0.0.7"})
    detail = _items(board)[0]["details"]["error"]
    assert "hunter9" not in detail and "10.0.0.7" not in detail


def test_the_activity_log_goes_on_after_fifty_with_few_reads(board, owner):
    def reads():
        with CaptureQueriesContext(
            connection,
        ) as found:
            _call(board, "activity")
        return len(found)

    for _n in range(5):
        _event("profile.updated", owner, target=owner.person)
    few = reads()
    for _n in range(55):
        _event("profile.updated", owner, target=owner.person)
    assert reads() <= few
    first = _call(board, "activity", about="profile updated")
    assert (first["shown"], first["total"], first["next_start"]) == (50, 60, 50)
    assert _call(board, "activity", about="profile updated", start=50)["next_start"] is None


def test_reading_changes_nothing(board, owner):
    record_event("profile.updated", actor=owner)
    before = AuditEvent.objects.count()
    connector_activity.activity(board, {})
    connector_activity.messages_sent(board, {})
    assert AuditEvent.objects.count() == before


def test_a_day_ends_at_midnight_here(board):
    today = timezone.localdate()
    noon = timezone.make_aware(datetime.datetime.combine(today, datetime.time(0, 0)))
    _event("feature.switched", board, occurred_at=noon - datetime.timedelta(seconds=1))
    assert _call(board, "activity", days=1, about="feature")["total"] == 0
    assert _call(board, "activity", days=2, about="feature")["total"] == 1
