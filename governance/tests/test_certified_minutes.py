"""The certified PDF of approved minutes (D-MINUTES-COPY, owner 2026-12-23):
who attended and the office held that day, how the board approved the minutes,
the Secretary's certificate; live minutes in full, uploaded ones behind a cover
page; signed by the Secretary, downloaded by the board and the manager, checked
on Verify. Fictional data only."""

from __future__ import annotations

import datetime
import hashlib
import io
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models.fields.files import FieldFile
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import BoardSeat, Office, OfficeHolding, Person
from community.tests.factories import LotFactory, make_member
from core import pdf
from core.append_only import AppendOnlyError
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from documents import esign
from documents import public_verify as pv
from documents import services as documents
from documents.models import Document
from governance import agenda, live_minutes, services
from governance import certified_minutes as copies
from governance.models import AgendaItem, CertifiedMinutes, Meeting, MeetingPublication
from governance.tests.test_live_meeting_090 import (  # noqa: F401
    PRIVATE_NOTE,
    _client,
    _item,
    _meeting,
    _post,
    _running,
    _vote_through,
    w,
)

pytestmark = pytest.mark.django_db


def _hold(user, office, *, start=None):
    with system_access("t"):
        OfficeHolding.objects.create(
            person=agenda._person(user),
            office=office,
            start_date=start or timezone.localdate() - datetime.timedelta(days=100),
        )


def _name(user):
    return agenda._person(user).display_name


@pytest.fixture
def officers(w):  # noqa: F811
    _hold(w["board"][0], Office.PRESIDENT)
    _hold(w["board"][1], Office.SECRETARY)
    return w


def _page(m):
    return reverse("certified_minutes", args=[m.pk])


def _answers(w, m, absent=(), **more):  # noqa: F811
    data = {
        f"there_{agenda._person(u).pk}": "absent" if u in absent else "present" for u in w["board"]
    }
    shown = {"approval": copies.approval_of(m).pk, "listed": copies.shown(copies.rows_for(m))}
    return {**data, **shown, **more}


def _published(w, *, present=3, mode="now"):  # noqa: F811
    m, clients = _running(w, present=present)
    item = _item(m, w["board"][0])
    secret = _item(m, w["board"][0], title="Collections matter", private=True)
    _vote_through(m, clients[:present], item)
    _post(clients[0], m, "item", item=secret.pk)
    _post(clients[0], m, "end")
    review = reverse("live_minutes", args=[m.pk])
    minutes = live_minutes.minutes_of(m)
    clients[0].post(review, {"action": "edit", "text": minutes.text, "private": PRIVATE_NOTE})
    clients[0].post(review, {"action": "send", "mode": mode})
    m.refresh_from_db()
    return m, clients


def _approve_all(m, clients, count=2):
    review = reverse("live_minutes", args=[m.pk])
    for c in clients[:count]:
        c.post(review, {"action": "approve", "sha": live_minutes.minutes_of(m).sha256})
    m.refresh_from_db()
    assert live_minutes.minutes_of(m).published_at


def _file(client, m):
    response = client.get(reverse("certified_minutes_file", args=[m.pk]))
    assert response.status_code == 200
    return b"".join(response.streaming_content)


def _uploaded(
    w,  # noqa: F811
    *,
    data=None,
    name="first-meeting.pdf",
    ctype="application/pdf",
    approve=True,
    **kwargs,
):
    b = w["board"]
    m = _meeting(b[0], title="Organizational meeting", **kwargs)
    Meeting.objects.filter(pk=m.pk).update(status="held")
    m.refresh_from_db()
    if data is None:
        data = pdf.render([("normal", "Typed minutes of the first meeting")])
    services.upload_minutes(m, file=SimpleUploadedFile(name, data, content_type=ctype), actor=b[0])
    m.refresh_from_db()
    if approve:
        services.approve_minutes(m, note="Approved 3-0 at the next meeting", actor=b[0])
    return m


def test_the_secretary_signs_a_live_meetings_minutes(officers):
    w = officers  # noqa: F811
    m, clients = _published(w, present=2)
    _approve_all(m, clients)
    away = w["board"][2]
    page = clients[1].get(_page(m)).content.decode()
    assert "I certify that the minutes above" in page and 'data-testid="certified-sign"' in page
    assert clients[1].post(_page(m), _answers(w, m, absent=[away])).status_code == 302
    data = _file(clients[0], m)
    text = " ".join(pdf_text(data).split())
    copy = CertifiedMinutes.objects.get()
    assert copy.sha256 == hashlib.sha256(data).hexdigest() and copies.REF_RE.match(copy.ref)
    assert copy.ref in text and "Check it at" in text
    for user, office, there in (
        (w["board"][0], "President", "Present"),
        (w["board"][1], "Secretary", "Present"),
        (away, "Director", "Absent"),
    ):
        assert f"{_name(user)} {office} {there}" in text
    # The table stands in for the text's own attendance lines; the rest is word for word.
    assert "Present (board)" not in text and "Absent (board)" not in text
    assert "Quorum: 2 of 3" in text and "Moved: Repave the pool deck." in text
    assert "Adjourned" in text and "(draft)" not in text
    # How the board approved them: each member, with the office and the time.
    assert "2 of 3 serving board members" in text
    assert f"/s/ {_name(w['board'][1])}, Secretary" in text
    assert "Secretary's certificate" in text
    assert "Signed in the portal after a fresh passkey or authenticator check" in text


def test_executive_session_business_never_prints(officers):
    m, clients = _published(officers)
    _approve_all(m, clients)
    clients[1].post(_page(m), _answers(officers, m))
    text = pdf_text(_file(clients[1], m))
    assert "Zebra" not in text and "Collections matter" not in text


def test_an_executive_sessions_minutes_have_no_copy(officers):
    b = officers["board"]
    m = _meeting(b[0], kind="executive")
    assert "only" in copies.refusal(m)
    with pytest.raises(copies.CopyError):
        copies.certify(m, answers={}, approval_id=None, actor=b[1])
    assert "certified-refusal" in _client(b[1]).get(_page(m)).content.decode()


def test_drafts_have_no_copy(officers):
    m, clients = _published(officers)
    assert "approves the minutes first" in clients[1].get(_page(m)).content.decode()
    answers = {r.person_id: ("present", "") for r in copies.rows_for(m)}
    with pytest.raises(copies.CopyError, match="approves the minutes first"):
        copies.certify(m, answers=answers, approval_id=None, actor=officers["board"][1])
    assert not CertifiedMinutes.objects.exists()
    assert clients[1].get(reverse("certified_minutes_file", args=[m.pk])).status_code == 404


def test_minutes_approved_by_vote_at_the_next_meeting(officers):
    w = officers  # noqa: F811
    from governance import minutes_item

    m, clients = _published(w, mode="next")
    Meeting.objects.filter(pk=m.pk).update(starts_at=timezone.now() - datetime.timedelta(minutes=9))
    m.refresh_from_db()
    later = _meeting(w["board"][0], title="Next meeting", ago=1)
    # Item 2, "Approve the minutes of ...", is on the agenda from the start.
    item = AgendaItem.objects.unscoped("t").get(
        source_key=minutes_item.SOURCE_KEY, source_id=m.pk, meeting=later
    )
    _post(clients[0], later, "start")
    for c in clients:
        _post(c, later, "check_in")
    _vote_through(later, clients, item, choices=("approve", "approve", "abstain"))
    m.refresh_from_db()
    assert live_minutes.minutes_of(m).published_at
    clients[1].post(_page(m), _answers(w, m))
    text = " ".join(pdf_text(_file(clients[1], m)).split())
    assert "Approved by the board at its meeting on" in text and "(2-0)" in text
    assert f"{_name(w['board'][0])} President Approved" in text
    assert f"{_name(w['board'][2])} Director Abstained" in text


def test_a_vote_typed_in_later_gives_the_day_of_its_meeting(officers):
    w = officers  # noqa: F811
    from governance import minutes_item

    m = _uploaded(w, approve=False, ago=6 * 1440)
    later = _meeting(w["board"][0], title="Next meeting", ago=4 * 1440)
    item = AgendaItem.objects.unscoped("t").get(
        source_key=minutes_item.SOURCE_KEY, source_id=m.pk, meeting=later
    )
    votes = {agenda._person(u).pk: "approve" for u in w["board"]}
    agenda.record_meeting_votes(item, votes=votes, actor=w["board"][0])
    m.refresh_from_db()
    approval = copies.approval_of(m)
    day = timezone.localdate(later.starts_at)
    assert approval.approved_on > day and copies.approved_on(m, approval) == day
    c = _client(w["board"][1])
    c.post(_page(m), _answers(w, m))
    text = " ".join(pdf_text(_file(c, m)).split())
    said = f"Approved by the board on {copies._day(day)}."
    entered = f"Approved by the board on {copies._day(approval.approved_on)}"
    assert said in text and entered not in text
    assert said in copies.status_words(CertifiedMinutes.objects.get())


def test_uploaded_minutes_get_a_cover_page_and_keep_their_own(officers):
    m = _uploaded(officers)
    c = _client(officers["board"][1])
    page = c.get(_page(m)).content.decode()
    assert "I certify that the attached minutes" in page and " checked" not in page
    # Nothing is assumed: each member must be answered for.
    missing = _answers(officers, m)
    missing.pop(next(iter(missing)))
    assert c.post(_page(m), missing).status_code == 400
    assert not CertifiedMinutes.objects.exists()
    c.post(_page(m), _answers(officers, m, absent=[officers["board"][2]]))
    data = _file(c, m)
    text = " ".join(pdf_text(data).split())
    assert copies._pages(data) == 2
    assert "Typed minutes of the first meeting" in text
    assert "Quorum: 2 of 3 serving board members present, 2 needed: met." in text
    assert "Approved 3-0 at the next meeting" in text and "first-meeting.pdf" in text
    assert f"Recorded in the portal by {_name(officers['board'][0])}, President" in text


def test_minutes_that_are_not_a_pdf_are_refused(officers):
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (20, 20)).save(out, "PNG")
    m = _uploaded(officers, data=out.getvalue(), name="scan.png", ctype="image/png")
    assert "not a PDF" in _client(officers["board"][1]).get(_page(m)).content.decode()


def test_an_office_is_chosen_only_where_the_register_has_none(officers):
    w = officers  # noqa: F811
    treasurer = w["board"][2]
    _hold(treasurer, Office.TREASURER, start=timezone.localdate())
    m = _uploaded(w, ago=60 * 24 * 3)
    rows = {r.person_id: r for r in copies.rows_for(m)}
    row = rows[agenda._person(treasurer).pk]
    assert row.office == "" and row.suggested == "Director" and "Treasurer" in row.offices
    assert rows[agenda._person(w["board"][0]).pk].office == "President"
    c = _client(w["board"][1])
    key = f"office_{row.person_id}"
    president = f"office_{agenda._person(w['board'][0]).pk}"
    assert c.post(_page(m), _answers(w, m, **{key: "Emperor"})).status_code == 400
    c.post(_page(m), _answers(w, m, **{key: "Treasurer", president: "Director"}))
    offices = {a["person_id"]: a["office"] for a in CertifiedMinutes.objects.get().attendance}
    assert offices[row.person_id] == "Treasurer"
    assert offices[agenda._person(w["board"][0]).pk] == "President"  # the register's stands


def test_a_first_meeting_before_the_register_lists_todays_board(officers):
    m = _uploaded(officers, ago=60 * 24 * 300)
    with system_access("t"):
        day = timezone.localdate(m.starts_at)
        assert not BoardSeat.objects.active(day).exists()
    rows = copies.rows_for(m)
    assert len(rows) == 3 and all(r.office == "" and r.offices for r in rows)
    assert {r.suggested for r in rows} == {"President", "Secretary", "Director"}


def test_the_table_never_contradicts_the_approved_text(officers):
    m, clients = _published(officers, present=2)
    _approve_all(m, clients)
    response = clients[1].post(_page(m), _answers(officers, m))
    assert response.status_code == 400
    assert "list different people as absent" in response.content.decode()
    assert not CertifiedMinutes.objects.exists()


def _people(w):  # noqa: F811
    return [agenda._person(u) for u in w["board"]]


def _said(person, present, office="Director", name=None):
    return {
        "person_id": person.pk,
        "name": name or person.display_name,
        "office": office,
        "present": present,
        "joined": "",
    }


@pytest.mark.parametrize("roles", [True, False], ids=["with_offices", "names_only"])
def test_the_attendance_lines_are_read_with_or_without_offices(w, roles):  # noqa: F811
    a, b, c = _people(w)
    pres, sec, dire = (", President", ", Secretary", ", Director") if roles else ("", "", "")
    text = (
        "Title\n"
        f"Present (board): {a.display_name}{pres} (own device, 7:02 PM).\n"
        f"Absent (board): {b.display_name}{sec}{';' if roles else ','} {c.display_name}{dire}.\n"
        "Quorum: 1 of 3"
    )
    said = [_said(a, True, "President"), _said(b, False, "Secretary"), _said(c, False)]
    # The table takes over how they joined as the approved text has it.
    assert copies._check_text(text, said) == (
        "Title\nQuorum: 1 of 3",
        {a.pk: "Own device, 7:02 PM"},
    )
    with pytest.raises(copies.CopyError, match="as absent"):
        copies._check_text(text, [said[0], _said(b, True, "Secretary"), said[2]])


def test_a_line_that_says_more_than_the_table_stays_word_for_word(w):  # noqa: F811
    a, b, c = _people(w)
    said = [_said(a, True), _said(b, False), _said(c, False)]
    for line in (
        f"Absent (board): {b.display_name}.",  # leaves someone out
        f"Present (board): {a.display_name} (QR code, 7:05 PM; left 7:40 PM).",
        f"Present (board): {a.display_name} (own device, 7:05 PM); Robin Counsel, attorney.",
    ):
        assert copies._check_text(line, said) == (line, {})


@pytest.mark.parametrize(
    "words",
    [
        "Everyone except",
        "All of the board members were present except for",
        "All but",
        "All present except",
        "The full board except",
        "All five members except",
        "All directors were present, in person or by phone, except",
        "All (5) except",
        "The board except",
        "Every member excluding",
        "All except:",
    ],
)
def test_everyone_except_someone_reads_them_as_absent(w, words):  # noqa: F811
    """#566: "everyone except Pat Lee" was read as naming Pat Lee present."""
    a, b, c = _people(w)
    line = f"Present (board): {words} {c.display_name}."
    right = [_said(a, True), _said(b, True), _said(c, False)]
    assert copies._check_text(line, right) == (line, {})
    with pytest.raises(copies.CopyError, match="as absent"):
        copies._check_text(line, [_said(a, True), _said(b, False), _said(c, True)])


def test_an_absent_name_with_an_initial_or_junior_is_read_whole():
    parts = copies._said_of(
        "Present (board): Everyone except Pat J. Lee and Sam Roe Jr. (ill).", True
    )
    assert parts[0][0].strip() == "Pat J. Lee and Sam Roe Jr." and parts[0][1] is False
    parts = copies._said_of("Present (board): All but Pat Lee. Robin Counsel came too.", True)
    assert parts[0] == ("Pat Lee", False)
    assert "Robin Counsel" in parts[1][0] and parts[1][1] is True
    parts = copies._said_of(
        "Present (board): Everyone except Pat Lee, away until 7:20 p.m. Sam Roe took notes.", True
    )
    assert "Sam Roe" in parts[1][0] and parts[1][1] is True
    line = "Present (board): Everyone present, but Sam Roe joined by phone."
    assert copies._said_of(line, True) == [(line, True)]
    # A name before the exception still counts as present.
    parts = copies._said_of("Present (board): All and Pat Lee except Sam Roe.", True)
    assert "Pat Lee" in parts[1][0] and parts[1][1] is True


def test_an_office_the_minutes_do_not_give_is_refused(w):  # noqa: F811
    a, _b, _c = _people(w)
    line = f"Present (board): {a.display_name}, Treasurer (own device, 7:05 PM)."
    with pytest.raises(copies.CopyError, match="another office"):
        copies._check_text(line, [_said(a, True, "President")])
    assert copies._check_text(line, [_said(a, True, "Treasurer")])[0] == ""
    pro_tem = f"Present (board): {a.display_name}, Secretary pro tem (own device, 7:05 PM)."
    assert copies._check_text(pro_tem, [_said(a, True, "Director")]) == (pro_tem, {})
    names = {"Mary Holt": {1}, "Anna Mary Holt": {2}}
    said = [{"person_id": 1, "office": "Director"}, {"person_id": 2, "office": "President"}]
    assert copies._other_office("Anna Mary Holt, President (own device).", said, names) == ""
    both = [{"person_id": 1, "office": "Secretary and Treasurer"}]
    assert copies._other_office("Mary Holt, Treasurer and Secretary.", both, names) == ""


def test_someone_renamed_since_the_meeting_is_still_found(w):  # noqa: F811
    a, _b, _c = _people(w)
    line = f"Present (board): {a.display_name}."
    assert copies._check_text(line, [_said(a, True, name="Morgan Earlier")]) == ("", {})


def test_people_with_one_name_or_a_name_inside_another(w):  # noqa: F811
    a, b, _c = _people(w)
    with system_access("t"):
        Person.objects.filter(pk__in=[a.pk, b.pk]).update(display_name="Pat Lee")
    text = "Present (board): Pat Lee, Director (own device, 7:02 PM).\nAbsent (board): Pat Lee."
    said = [_said(a, True, name="Pat Lee"), _said(b, False, name="Pat Lee")]
    assert copies._check_text(text, said)[0] == ""
    assert copies._names_in("Pat Lee Smith.", {"Pat Lee": {1}, "Pat Lee Smith": {2}}) == {
        "Pat Lee Smith"
    }


def test_a_partly_recorded_board_can_be_completed(officers):
    w = officers  # noqa: F811
    a, b, c = _people(w)
    m = _uploaded(w, ago=5 * 1440)
    day = timezone.localdate(m.starts_at)
    with system_access("t"):
        BoardSeat.objects.filter(person=c).update(term_start=day + datetime.timedelta(days=1))
    rows = {r.person_id: r for r in copies.rows_for(m)}
    assert rows[c.pk].optional and rows[c.pk].left_out and not rows[a.pk].optional
    client = _client(w["board"][1])
    page = client.get(_page(m)).content.decode()
    assert page.count("Not on the board that day") == 1
    data = _answers(w, m)
    data[f"there_{c.pk}"] = "none"
    assert client.post(_page(m), data).status_code == 302
    assert {x["person_id"] for x in CertifiedMinutes.objects.get().attendance} == {a.pk, b.pk}


def test_nobody_on_record_is_left_out_or_given_an_office_already_held(officers):
    w = officers  # noqa: F811
    a, b, c = _people(w)
    m = _uploaded(w, ago=5 * 1440)
    everyone = {p.pk: ("present", "") for p in (a, b, c)}
    with pytest.raises(copies.CopyError, match="present or absent"):
        copies.confirmed(m, {**everyone, a.pk: ("none", "")})
    day = timezone.localdate(m.starts_at)
    with system_access("t"):
        BoardSeat.objects.filter(person=c).update(term_start=day + datetime.timedelta(days=1))
    with pytest.raises(copies.CopyError, match="can't both be Secretary"):
        copies.confirmed(m, {**everyone, c.pk: ("present", "Secretary")})


def test_long_names_and_two_offices_are_never_cut():
    row = ("Alexandria Featherstone-Hollis", "Secretary and Vice president", "Present", "x " * 40)
    lines = copies._wrapped(row, copies.TABLE_COLS)
    text = "\n".join(lines)
    assert "\u2026" not in text and "..." not in text
    words = set(text.split())
    assert {"Alexandria", "Secretary", "president", "Present"} <= words
    assert "Featherstone-" in words and "Hollis" in words


def test_minutes_corrected_while_the_page_was_open_are_read_first(officers):
    m = _uploaded(officers)
    client = _client(officers["board"][1])
    data = _answers(officers, m)
    with system_access("t"):
        doc = Document.objects.get(pk=m.minutes_document_id)
    fixed = pdf.render([("normal", "Corrected minutes")])
    documents.add_version(
        doc,
        file=SimpleUploadedFile("fixed.pdf", fixed, content_type="application/pdf"),
        actor=officers["board"][0],
    )
    services.approve_minutes(m, note="Corrected", actor=officers["board"][0])
    response = client.post(_page(m), data)
    assert response.status_code == 400
    assert "corrected after you opened this page" in response.content.decode()
    assert not CertifiedMinutes.objects.exists()


def test_offices_changed_while_the_page_was_open_are_checked_again(officers):
    m = _uploaded(officers)
    client = _client(officers["board"][1])
    data = _answers(officers, m)
    _hold(officers["board"][2], Office.TREASURER)
    response = client.post(_page(m), data)
    assert response.status_code == 400
    assert "changed after you opened this page" in response.content.decode()
    assert not CertifiedMinutes.objects.exists()


def test_the_president_signs_while_the_secretarys_login_is_off(officers):
    w = officers  # noqa: F811
    m = _uploaded(w)
    assert not copies.may_sign(w["board"][0])
    type(w["board"][1]).objects.filter(pk=w["board"][1].pk).update(is_active=False)
    client = _client(w["board"][0])
    page = client.get(_page(m)).content.decode()
    assert "I am the President of" in page and "Approved 3-0 at the next meeting" in page
    assert client.post(_page(m), _answers(w, m)).status_code == 302
    assert CertifiedMinutes.objects.get().signer_office == "President"


def test_a_secretary_without_the_approval_of_minutes_is_told_why(officers, monkeypatch):
    m = _uploaded(officers)
    secretary = officers["board"][1]
    client = _client(secretary)
    real = copies.policy.can

    def can(user, action, *args, **kwargs):
        if action == "minutes.adopt" and user.pk == secretary.pk:
            return False
        return real(user, action, *args, **kwargs)

    monkeypatch.setattr(copies.policy, "can", can)
    page = client.get(_page(m)).content.decode()
    assert "Board permissions gives the approval of minutes to other offices only" in page
    assert "ask them to open this page" not in page and 'data-testid="certified-sign"' not in page
    # And after a first copy, in place of the form for a corrected one.
    monkeypatch.setattr(copies.policy, "can", real)
    client.post(_page(m), _answers(officers, m))
    assert CertifiedMinutes.objects.count() == 1
    monkeypatch.setattr(copies.policy, "can", can)
    page = client.get(_page(m)).content.decode()
    assert "Board permissions gives the approval of minutes to other offices only" in page
    assert "You can download it here afterwards" not in page


def test_a_secretary_without_a_board_seat_leaves_it_to_the_president(w):  # noqa: F811
    _hold(w["board"][0], Office.PRESIDENT)
    _hold(make_member(), Office.SECRETARY)
    assert copies.signer_office() == Office.PRESIDENT
    assert copies.may_sign(w["board"][0])


def test_layers_switched_off_in_the_file_stay_off(officers):
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject, TextStringObject

    writer = PdfWriter()
    writer.add_blank_page(200, 200)
    layer = writer._add_object(
        DictionaryObject(
            {
                NameObject("/Type"): NameObject("/OCG"),
                NameObject("/Name"): TextStringObject("Notes"),
            }
        )
    )
    off = DictionaryObject({NameObject("/OFF"): ArrayObject([layer])})
    writer.root_object[NameObject("/OCProperties")] = DictionaryObject(
        {NameObject("/OCGs"): ArrayObject([layer]), NameObject("/D"): off}
    )
    out = io.BytesIO()
    writer.write(out)
    m = _uploaded(officers, data=out.getvalue())
    client = _client(officers["board"][1])
    client.post(_page(m), _answers(officers, m))
    root = PdfReader(io.BytesIO(_file(client, m))).root_object
    assert root["/OCProperties"]["/D"]["/OFF"][0].get_object()["/Name"] == "Notes"


def test_a_file_with_no_room_for_a_cover_is_refused_first(officers, settings):
    m = _uploaded(officers)
    assert copies.refusal(m) == ""
    settings.DOCUMENT_MAX_BYTES = copies.COVER_BYTES
    assert "too large to add a cover page" in copies.refusal(m)


def _locked_pdf():
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf.render([("normal", "Minutes")]))))
    writer.encrypt("fictional-password", algorithm="AES-256")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.mark.parametrize(
    ("data", "pages", "said"),
    [
        (_locked_pdf, 500, "has a password"),
        (lambda: b"%PDF-1.4 cut off", 500, "can't be read as a PDF"),
        (lambda: pdf.render([("normal", "Minutes")]), 0, "has more than 0 pages"),
    ],
    ids=["password", "unreadable", "long"],
)
def test_a_file_no_copy_can_be_made_of_is_said_first(officers, monkeypatch, data, pages, said):
    """#566: the officer signed first, then met a failure page."""
    from documents import esign_pdf

    m = _uploaded(officers, data=data())
    monkeypatch.setattr(esign_pdf, "MAX_PAGES", pages)
    monkeypatch.setattr(esign_pdf.page_count, "__defaults__", (pages,))
    assert said in copies.refusal(m)
    page = _client(officers["board"][1]).get(_page(m)).content.decode()
    assert said in page.replace("&#x27;", "'")


def test_who_signs_and_who_downloads(officers, client):
    w = officers  # noqa: F811
    m = _uploaded(w)
    president = _client(w["board"][0])
    assert "certified-waiting" in president.get(_page(m)).content.decode()
    assert president.post(_page(m), _answers(w, m)).status_code == 404
    manager = _client(w["manager"])
    assert manager.post(_page(m), _answers(w, m)).status_code == 404
    with pytest.raises(copies.CopyError):
        copies.certify(m, answers={}, approval_id=None, actor=w["board"][0])
    _client(w["board"][1]).post(_page(m), _answers(w, m))
    for c in (president, manager):
        assert _file(c, m).startswith(b"%PDF-")
    auditor = make_member(roles=["auditor"])
    other = make_member(lots=[LotFactory(street_address="9 Lakeview Lane")])
    for user in (w["owner"], other, auditor):
        c = _client(user)
        assert c.get(_page(m)).status_code == 404
        assert c.post(_page(m), _answers(w, m)).status_code == 404
        assert c.get(reverse("certified_minutes_file", args=[m.pk])).status_code == 404
    assert client.get(_page(m)).status_code == 302  # signed out: the sign-in page


def test_the_president_signs_while_there_is_no_secretary(w):  # noqa: F811
    _hold(w["board"][0], Office.PRESIDENT)
    m = _uploaded(w)
    c = _client(w["board"][0])
    c.post(_page(m), _answers(w, m))
    text = pdf_text(_file(c, m))
    assert "Officer's certificate" in text and "I am the President of" in text


def test_a_correction_is_another_copy_and_a_second_press_is_not(officers):
    m = _uploaded(officers)
    c = _client(officers["board"][1])
    c.post(_page(m), _answers(officers, m))
    first = CertifiedMinutes.objects.get()
    assert c.post(_page(m), _answers(officers, m)).status_code == 400  # pressed twice
    assert CertifiedMinutes.objects.count() == 1
    c.post(_page(m), _answers(officers, m, absent=[officers["board"][2]], replaces=first.pk))
    latest = CertifiedMinutes.objects.order_by("-pk").first()
    assert latest.pk != first.pk and latest.ref in pdf_text(_file(c, m))
    replaced = pv.check_code(first.ref).outcome
    assert "Replaced since by a corrected copy" in replaced and latest.ref not in replaced
    assert "Replaced" not in pv.check_code(latest.ref).outcome


def test_verify_matches_the_file_and_the_code(officers, client):
    m = _uploaded(officers)
    secretary = officers["board"][1]
    c = _client(secretary)
    c.post(_page(m), _answers(officers, m, absent=[officers["board"][2]]))
    data, copy = _file(c, m), CertifiedMinutes.objects.get()
    for answer in (pv.check_file(data), pv.check_code(copy.ref.lower())):
        assert answer.genuine and answer.kind == "minutes"
        assert "Organizational meeting" in answer.title
        assert f"Certified by {_name(secretary)}, Secretary" in answer.outcome
        assert (_name(officers["board"][2]), "Director", "Absent") in answer.votes
    assert not pv.check_file(data + b" ").genuine
    assert not pv.check_code("M-2222222222").genuine
    page = client.post(reverse("public_verify"), {"code": copy.ref}).content.decode()
    assert "verify-minutes-genuine" in page and "Typed minutes" not in page
    result = esign.verify_copy(data, actor=officers["owner"])
    assert result.outcome == "minutes" and copy.ref == result.copy.ref


def test_corrected_minutes_need_a_new_copy(officers):
    m = _uploaded(officers)
    c = _client(officers["board"][1])
    c.post(_page(m), _answers(officers, m))
    copy = CertifiedMinutes.objects.get()
    with system_access("t"):
        doc = Document.objects.get(pk=m.minutes_document_id)
    fixed = pdf.render([("normal", "Corrected minutes")])
    documents.add_version(
        doc,
        file=SimpleUploadedFile("fixed.pdf", fixed, content_type="application/pdf"),
        actor=officers["board"][0],
    )
    assert c.get(reverse("certified_minutes_file", args=[m.pk])).status_code == 404
    assert "corrected after this copy" in pv.check_code(copy.ref).outcome


def test_verify_cautions_once_the_minutes_are_board_only(officers):
    m = _uploaded(officers)
    client = _client(officers["board"][1])
    client.post(_page(m), _answers(officers, m))
    copy = CertifiedMinutes.objects.get()
    assert "before relying" not in pv.check_code(copy.ref).outcome
    with system_access("t"):
        Document.objects.filter(pk=m.minutes_document_id).update(visibility="board")
    assert "Ask the board before relying on this copy" in pv.check_code(copy.ref).outcome


def test_publishing_the_agenda_again_keeps_the_approved_minutes(officers):
    """#565: a file made from the agenda became the current minutes, in place of the text
    the board approved."""
    m, clients = _published(officers)
    _approve_all(m, clients)
    first = agenda.latest_publication(m)
    again = agenda.publish(m, actor=officers["board"][0])
    assert again.number == first.number + 1
    assert (again.document, again.version, again.sha256, again.private_document) == (
        first.document,
        first.version,
        first.sha256,
        first.private_document,
    )
    assert again.document.versions.count() == first.document.versions.count()
    assert again.content["board"] == []
    assert live_minutes.undraft(live_minutes.minutes_of(m).text) in again.search_text


def test_publishing_again_puts_back_the_approved_file_an_older_release_replaced(officers):
    """#590: 0.179.1 and earlier filed one made from the agenda as the newest version."""
    m, clients = _published(officers)
    _approve_all(m, clients)
    board = officers["board"][0]
    first = agenda.latest_publication(m)
    wrong = agenda._file_pdf(
        agenda._render_pdf(first.content),
        title="t",
        filename=first.version.original_filename,
        folder=None,
        earlier=first.document,
        actor=board,
        request=None,
    )
    MeetingPublication.objects.create(
        meeting=m,
        number=first.number + 1,
        content=first.content,
        search_text="",
        document=wrong,
        version=wrong.current_version,
        sha256=wrong.current_version.sha256,
        published_by=board,
    )
    assert wrong.current_version.sha256 != first.sha256
    with (
        mock.patch.object(FieldFile, "open", side_effect=OSError("away")),
        pytest.raises(agenda.AgendaError, match="Try again"),
    ):
        agenda.publish(m, actor=board)
    # A newer approval of a board-only document is never filed for owners (EXP-101).
    from governance.models import LiveMinutes, MinutesApproval

    private = agenda._file_pdf(
        live_minutes._pdf("Board only", PRIVATE_NOTE),
        title="Board only",
        filename="private.pdf",
        folder=agenda._folder(agenda.BOARD_FOLDER, "board"),
        earlier=None,
        actor=board,
        request=None,
    )
    LiveMinutes.objects.filter(meeting=m).update(document=private)
    MinutesApproval.objects.create(
        meeting=m,
        document=private,
        version=private.current_version,
        approved_on=timezone.localdate(),
        recorded_by=board,
    )
    again = agenda.publish(m, actor=board)
    assert again.sha256 == first.sha256 and again.version_id != first.version_id
    m.refresh_from_db()
    assert services.minutes_approval(m) is not None  # the approved file, so no draft again
    # A correction the board adds afterwards stays, under the downloaded name too, however
    # often the agenda is published again.
    fixed = documents.add_version(
        again.document,
        file=SimpleUploadedFile(
            first.version.original_filename,
            agenda._render_pdf(first.content),
            content_type="application/pdf",
        ),
        note="Corrected",
        actor=board,
    )
    for _ in range(2):
        assert agenda.publish(m, actor=board).version_id == fixed.pk
    assert services.minutes_approval(m) is None  # it needs its own approval


def test_the_minutes_file_is_read_once(officers, monkeypatch):
    from documents import esign_pdf

    m = _uploaded(officers)
    read = []
    real = esign_pdf.page_count
    monkeypatch.setattr(
        esign_pdf, "page_count", lambda data, **kw: read.append(1) or real(data, **kw)
    )
    assert copies.refusal(m) == "" and copies.refusal(m) == ""
    assert len(read) <= 1


def test_a_store_that_was_away_for_a_moment_is_not_remembered(officers):
    from django.core.cache import cache

    m = _uploaded(officers)
    cache.clear()
    with mock.patch.object(FieldFile, "open", side_effect=OSError("away")):
        assert "Try again in a few minutes" in copies.refusal(m)
    assert copies.refusal(m) == ""
    # The file was fine, and is away while the copy is made.
    version = services.minutes_approval(m).version
    with (
        mock.patch.object(FieldFile, "open", side_effect=OSError("away")),
        pytest.raises(copies.CopyError, match="Try again"),
    ):
        copies._with_file(b"", version, "t")


def test_kept_for_good_filed_for_the_board_and_audited_by_ids(officers):
    m = _uploaded(officers)
    c = _client(officers["board"][1])
    c.post(_page(m), _answers(officers, m))
    _file(c, m)
    copy = CertifiedMinutes.objects.get()
    copy.signer_name = "Someone else"
    with pytest.raises(AppendOnlyError):
        copy.save()
    with system_access("t"):
        doc = Document.objects.get(pk=copy.document_id)
    assert doc.visibility == "board" and doc.folder.name == copies.FOLDER
    for action in ("meeting.minutes_certified", "meeting.minutes_copy_opened"):
        event = AuditEvent.objects.get(action=action)
        assert event.metadata == {"meeting_id": m.pk, "copy_id": copy.pk}
    # Never offered as a meeting's own minutes.
    from governance import packets

    assert doc.pk not in packets.minutes_choices(officers["board"][0]).values_list("pk", flat=True)


def test_the_meeting_page_links_to_it_once_approved(officers):
    m = _uploaded(officers)
    page = _client(officers["board"][0]).get(
        reverse("meeting_detail", args=[m.pk]) + "?step=minutes"
    )
    assert _page(m) in page.content.decode()


@pytest.mark.parametrize("title", ["Dr.", "Ms.", "Mr.", "Mrs."])
def test_a_title_before_the_excepted_name_is_no_end_of_sentence(w, title):  # noqa: F811
    a, b, c = _people(w)
    line = f"Present (board): Everyone except {title} {c.display_name}."
    assert copies._check_text(line, [_said(a, True), _said(b, True), _said(c, False)])[1] == {}


@pytest.mark.parametrize(
    "after",
    ["({} joined by phone)", ", with {} presiding", "while {} took notes", ", and that {} left"],
)
def test_words_about_somebody_else_except_nobody_more(w, after):  # noqa: F811
    a, b, c = _people(w)
    line = f"Present (board): Everyone except {c.display_name} {after.format(b.display_name)}."
    assert copies._check_text(line, [_said(a, True), _said(b, True), _said(c, False)])[1] == {}


def test_everyone_except_that_somebody_left_excepts_nobody():
    line = "Present (board): Everyone, except that Sam Roe left at 8 pm."
    assert copies._said_of(line, True) == [(line, True)]


def test_everyone_except_one_is_refused_when_the_table_has_another_absent(w):  # noqa: F811
    a, b, c = _people(w)
    line = f"Present (board): Everyone except {c.display_name}."
    said = [_said(a, True), _said(b, False), _said(c, False)]
    with pytest.raises(copies.CopyError, match="everyone was present"):
        copies._check_text(line, said)
    # Named on the line of those absent: the minutes say so themselves.
    text = f"{line}\nAbsent (board): {b.display_name} and {c.display_name}, both ill."
    assert copies._check_text(text, said) == (text, {})
    # Words about some of the board only leave the others open.
    some = f"Present (board): All officers except {c.display_name}."
    assert copies._check_text(some, said) == (some, {})


def test_a_minutes_file_up_to_the_copys_own_limit_is_accepted(monkeypatch):
    from types import SimpleNamespace

    from documents import esign_pdf

    seen = []
    monkeypatch.setattr(esign_pdf, "page_count", lambda data, limit=None: seen.append(limit) or 460)
    version = SimpleNamespace(
        sha256="long", file=SimpleNamespace(open=lambda mode: io.BytesIO(b"%PDF"))
    )
    assert copies._file_problem(version) == ""
    assert seen == [esign_pdf.MAX_PAGES]


def test_a_minutes_file_that_cannot_be_read_is_said_not_failed():
    from types import SimpleNamespace

    def away(mode):
        raise OSError("store away")

    version = SimpleNamespace(sha256="away", file=SimpleNamespace(open=away))
    assert "can't be read right now" in copies._file_problem(version)


@pytest.mark.parametrize(
    "named",
    [
        "{} (ill) and {} (away)",
        "{} (Secretary) and {} (Treasurer)",
        "{}, with regrets, and {}",
        "{} and {}, who left at 8 P.M. Robin Counsel took notes",
    ],
)
def test_every_excepted_name_is_read(w, named):  # noqa: F811
    a, b, c = _people(w)
    line = f"Present (board): Everyone except {named.format(b.display_name, c.display_name)}."
    offices = ("Secretary", "Treasurer") if "(Secretary)" in named else ("Director", "Director")
    right = [_said(a, True), _said(b, False, offices[0]), _said(c, False, offices[1])]
    assert copies._check_text(line, right) == (line, {})
    with pytest.raises(copies.CopyError):
        copies._check_text(line, [right[0], right[1], _said(c, True, offices[1])])


def test_a_name_after_the_sentence_is_not_excepted():
    line = "Present (board): Everyone except Pat Lee, who left at 8 P.M. Sam Roe presided."
    parts = copies._said_of(line, True)
    assert "Sam Roe" not in parts[0][0] and "Sam Roe" in parts[1][0]


@pytest.mark.parametrize("words", ["All but one member", "All but two members", "Everyone but me"])
def test_an_exception_without_a_name_leaves_it_open(w, words):  # noqa: F811
    a, b, c = _people(w)
    line = f"Present (board): {words}."
    assert copies._check_text(line, [_said(a, True), _said(b, True), _said(c, False)])[0] == line


@pytest.mark.parametrize("some", ["All of the officers", "All the officers", "All three officers"])
def test_all_officers_are_not_the_whole_board(w, some):  # noqa: F811
    a, b, c = _people(w)
    line = f"Present (board): {some} except {b.display_name}."
    said = [_said(a, True), _said(b, False), _said(c, False)]
    assert copies._check_text(line, said) == (line, {})
