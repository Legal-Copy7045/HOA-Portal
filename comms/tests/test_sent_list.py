"""The board's list of sent email (D-SENT-LIST, owner 2026-12-22: "can I see
in AWS the emails send and who they went to?"): Sends and deliveries shows each
email's subject and who it went to, is searched by them, and hides what one
viewer may not see: sign-in mail, items they can't open or are recused from,
and board notifications not meant for them."""

from __future__ import annotations

import datetime

import pytest
from django.core.mail import EmailMessage, send_mail
from django.urls import reverse
from django.utils import timezone

from comms import mailhold, notify, sends, sent_detail
from comms.models import OutgoingEmail, SentEmailDetail
from comms.tests.test_sends import _rows, fake  # noqa: F401
from community import services as community
from community.models import Role
from community.tests.factories import (
    LotFactory,
    PersonFactory,
    days_ago,
    make_member,
)
from core import email as portal_email
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db
TO = "jordan@example.com"


@pytest.fixture(autouse=True)
def _relay(fake):  # noqa: F811
    return fake


def _page(client, user, query=""):
    client.force_login(user)
    response = client.get(reverse("sends") + query)
    assert response.status_code == 200
    return response.content.decode()


def _csv(client, user, query=""):
    client.force_login(user)
    return client.get(reverse("sends") + (query or "?") + "&export=csv").content.decode()


def _detail():
    with system_access("t"):
        return SentEmailDetail.objects.get()


def _seen(user):
    (row,) = sends.withhold(user, _rows())
    return row


@pytest.mark.parametrize(
    "address,short",
    [(TO, "j•••@example.com"), ("", "•••"), ("nothing", "•••"), ("@example.com", "•••")],
    ids=["usual", "empty", "no-at", "no-local"],
)
def test_an_address_is_shortened(address, short):
    assert sent_detail.shorten(address) == short


def test_the_list_shows_the_subject_and_who_it_went_to(client):
    board = make_member(board=True)
    owner = make_member(lots=[LotFactory()], email=TO)
    send_mail("Pond path closed\n Friday", "The text", None, [TO, "vendor@example.net"])
    page = _page(client, board)
    assert "Pond path closed Friday" in page
    assert owner.person.display_name in page and "j•••@example.com" in page
    assert "Not in People" in page and "v•••@example.net" in page
    assert TO not in page and "vendor@example.net" not in page and "The text" not in page
    out = _csv(client, board)
    assert "Pond path closed Friday" in out and "v•••@example.net" in out and TO not in out


def test_neither_the_text_nor_a_whole_address_is_stored():
    send_mail("Subject", "The text", None, [TO])
    detail = _detail()
    kept = str([getattr(detail, f.name) for f in detail._meta.fields])
    assert "Subject" in kept and TO not in kept and "The text" not in kept


def test_a_refused_email_has_its_subject_too(client, _relay):
    board = make_member(board=True)
    _relay.status["email/send"] = 503
    send_mail("Pond path closed", "B", None, [TO], fail_silently=True)
    assert "Pond path closed" in _page(client, board, "?show=flagged")


def test_search_finds_a_name_a_subject_or_nothing(client):
    board = make_member(board=True)
    owner = make_member(lots=[LotFactory()], email=TO)
    send_mail("Pond path closed", "B", None, [TO])
    send_mail("Budget meeting", "B", None, ["other@example.com"])
    found = _page(client, board, "?q=pond+PATH")
    assert "Pond path closed" in found and "Budget meeting" not in found
    found = _page(client, board, f"?q={owner.person.display_name}")
    assert "Pond path closed" in found and "Budget meeting" not in found
    assert 'data-testid="send-row"' not in _page(client, board, "?q=nothing-like-it")


def test_a_search_looks_back_ninety_days(client):
    board = make_member(board=True)
    long_ago = timezone.now() - datetime.timedelta(days=40)
    with system_access("t"):
        OutgoingEmail.objects.create(ref="old", provider="ses", mail_kind="other", sent_at=long_ago)
        SentEmailDetail.objects.create(ref="old", subject="Pond path closed", created_at=long_ago)
    assert "Pond path closed" not in _page(client, board)
    assert "Pond path closed" in _page(client, board, "?q=pond")


def test_one_persons_emails_from_their_page(client):
    board = make_member(board=True)
    owner = make_member(lots=[LotFactory()], email=TO)
    send_mail("Pond path closed", "B", None, [TO])
    send_mail("Budget meeting", "B", None, ["other@example.com"])
    client.force_login(board)
    person_page = client.get(reverse("person_detail", args=[owner.person.pk])).content.decode()
    link = f"{reverse('sends')}?person={owner.person.pk}"
    assert link in person_page
    page = _page(client, board, f"?person={owner.person.pk}")
    assert "Pond path closed" in page and "Budget meeting" not in page
    for bad in ("999999", "abc", "²"):
        assert client.get(reverse("sends"), {"person": bad}).status_code == 404


@pytest.mark.parametrize("how", ["signin", "kind", "security_notice"])
def test_mail_about_a_persons_own_login_keeps_no_subject(
    client, how, django_capture_on_commit_callbacks
):
    board = make_member(board=True)
    if how == "signin":
        with portal_email.signin_mail():
            send_mail("Code 482913", "B", None, [TO])
    elif how == "kind":
        headers = {portal_email.KIND_HEADER: portal_email.ACCOUNT}
        EmailMessage("Code 482913", "B", None, [TO], headers=headers).send()
    else:  # sent after the commit, once the block has ended
        with django_capture_on_commit_callbacks(execute=True), mailhold.security_notice():
            notify.send_now([TO], subject="Code 482913", body="B")
    detail = _detail()
    assert detail.private and detail.subject == ""
    page = _page(client, board)
    assert "482913" not in page and "about someone&#x27;s own login" in page


def test_an_email_nothing_marked_is_private():
    """Fail closed: a message without its marks never shows its subject."""
    message = EmailMessage("S", "B", None, [TO])
    message.portal_ref = "x"
    message.portal_subject = "S"
    sent_detail.record(message, [TO])
    assert _detail().private and _detail().subject == ""


@pytest.mark.parametrize("sender", ["mail_board", "send_now", "send_update"])
def test_a_board_notification_shows_its_subject_only_to_those_it_was_for(
    sender, django_capture_on_commit_callbacks
):
    """A board member left out (their own matter) learns that an email went,
    never what it said; one on a digest was meant to have it."""
    told, left_out = make_member(board=True), make_member(board=True)
    on_digest = make_member(board=True)
    from community.models import ContactProfile

    with system_access("t"):
        ContactProfile.objects.update_or_create(
            person=on_digest.person, defaults={"board_email_mode": "daily"}
        )
    to = [told.email, on_digest.email]
    with django_capture_on_commit_callbacks(execute=True):
        if sender == "mail_board":
            notify.mail_board(to, subject="Lien on a home", body="B")
        elif sender == "send_now":
            notify.send_now(to, subject="Lien on a home", body="B", board=True)
        else:
            notify.send_update(to, subject="Lien on a home", body="B", link="/x/", board=True)
    assert "Lien on a home" in _seen(told).subject
    assert "Lien on a home" in _seen(on_digest).subject
    hidden = _seen(left_out)
    assert hidden.subject == "" and hidden.no_subject == sends.NO_SUBJECT_BOARD
    assert hidden.to == told.person.display_name


def test_an_owner_email_is_not_taken_for_a_board_one():
    board = make_member(board=True)
    send_mail("Pond path closed", "B", None, [TO])
    assert _seen(board).subject == "Pond path closed"


def _request_mail(monkeypatch, *, opens):
    from django.http import Http404

    from comms import threads

    def subject_for(kind, pk, user):
        if not opens:
            raise Http404
        return object()

    monkeypatch.setattr(threads, "subject_for", subject_for)
    monkeypatch.setattr(threads, "_recused", lambda kind, obj, user: opens == "own")
    with portal_email.mail_about("thread.request", 12):
        send_mail("Your request #12: loud music", "B", None, [TO])


@pytest.mark.parametrize(
    "opens,words",
    [(False, sends.CLOSED_WORDS), ("own", sends.RECUSED_WORDS)],
    ids=["private-to-the-household", "own-matter"],
)
def test_mail_about_an_item_the_viewer_cant_open_shows_nothing_of_it(
    client, monkeypatch, opens, words
):
    board = make_member(board=True)
    _request_mail(monkeypatch, opens=opens)
    row = _seen(board)
    assert row.about == words
    assert not (row.subject or row.to or row.by or row.reference or row.recipients)
    # Search and the person filter run after it: they never find it.
    assert 'data-testid="send-row"' not in _page(client, board, "?q=music")
    assert "music" not in _page(client, board) + _csv(client, board)


def test_mail_about_an_item_the_viewer_can_open_is_shown(monkeypatch):
    board = make_member(board=True)
    _request_mail(monkeypatch, opens=True)
    assert _seen(board).subject.endswith("loud music")


def test_a_real_request_about_your_own_home_is_hidden():
    from operations.services import submit_request

    lot = LotFactory()
    mine = make_member(board=True, lots=[lot], since=days_ago(400))
    other = make_member(board=True)
    req = submit_request(
        lot=lot, request_type="general", subject="Loud music", description="At night", actor=mine
    )
    with portal_email.mail_about("thread.request", req.pk):
        send_mail("Your request: Loud music", "B", None, [TO])
    assert _seen(mine).about == sends.RECUSED_WORDS and not _seen(mine).subject
    assert "Loud music" in _seen(other).subject


@pytest.mark.parametrize("area", ["vote_reminder", "vote_cast"])
def test_who_has_voted_shows_only_to_those_who_may_see_turnout(area):
    with portal_email.mail_about(area, 3):
        send_mail("Vote by Friday: Budget", "B", None, [TO])
    assert _seen(make_member(board=True)).subject
    auditor = _seen(make_member(roles=[Role.AUDITOR]))
    assert not (auditor.subject or auditor.to or auditor.recipients)


def test_an_unknown_item_is_withheld_when_it_cannot_be_checked(monkeypatch):
    board = make_member(board=True)

    def boom(*args):
        raise RuntimeError

    monkeypatch.setattr(sends, "_send_matter", boom)
    with portal_email.mail_about("arc_request", 1):
        send_mail("Changes requested", "B", None, [TO])
    assert _seen(board).about == sends.RECUSED_WORDS and not _seen(board).subject


def test_an_older_email_without_a_record_says_so(client):
    board = make_member(board=True)
    with system_access("t"):
        OutgoingEmail.objects.create(ref="old", provider="ses", mail_kind="notice", recipients=3)
    page = _page(client, board)
    assert "Official notice" in page and "3 recipients" in page and sends.NO_SUBJECT_OLD in page


def test_subjects_are_removed_after_two_years_and_the_delivery_record_stays():
    send_mail("Pond path closed", "B", None, [TO])
    now = timezone.now()
    assert sent_detail.purge(now + datetime.timedelta(days=sent_detail.KEEP_DAYS - 1)) == 0
    assert sent_detail.purge(now + datetime.timedelta(days=sent_detail.KEEP_DAYS + 1)) == 1
    with system_access("t"):
        assert OutgoingEmail.objects.count() == 1 and not SentEmailDetail.objects.exists()


def test_a_missing_detail_never_stops_the_send(monkeypatch):
    monkeypatch.setattr(sent_detail, "shorten", lambda address: 1 / 0)
    assert send_mail("S", "B", None, [TO]) == 1
    with system_access("t"):
        assert OutgoingEmail.objects.count() == 1 and not SentEmailDetail.objects.exists()


def test_owners_never_open_the_list(client):
    client.force_login(make_member(lots=[LotFactory()]))
    for query in ("", "?q=pond", "?person=1", "?export=csv"):
        assert client.get(reverse("sends") + query).status_code in (403, 404)


def test_an_agenda_topic_stays_with_the_board(monkeypatch):
    """A topic about the owner's own home is private: the auditor can't open
    the board agenda, and a board member of that home is recused."""
    from governance import agenda
    from governance.models import TopicRequest

    lot = LotFactory()
    mine = make_member(board=True, lots=[lot], since=days_ago(400))
    owner = make_member(lots=[LotFactory()], email=TO)
    with system_access("t"):
        req = TopicRequest.objects.create(
            lot=lot, requested_by=owner, title="My lien", about_own_home=True
        )
    with portal_email.mail_about("agenda_topic", req.pk):
        send_mail("The board answered your topic “My lien”", "B", None, [TO])
    assert "My lien" in _seen(make_member(board=True)).subject
    assert _seen(mine).about == sends.RECUSED_WORDS and not _seen(mine).subject
    auditor = _seen(make_member(roles=[Role.AUDITOR]))
    assert auditor.about == sends.CLOSED_WORDS and not (auditor.subject or auditor.to)
    # The real sender says what it is about.
    told = {}
    monkeypatch.setattr(notify, "send_now", lambda emails, **kwargs: told.update(kwargs))
    agenda._notify_requester(req, subject="S", happened="H", todo="T")
    assert told["about"] == ("agenda_topic", req.pk)


@pytest.mark.parametrize("area", ["work_order", "owner_comm"])
def test_the_auditor_sees_the_delivery_but_not_the_subject_of_items_they_cannot_open(area):
    with portal_email.mail_about(area, 999):
        send_mail("Work order: roof at 5 Elm", "B", None, [TO])
    assert "roof" in _seen(make_member(board=True)).subject
    auditor = _seen(make_member(roles=[Role.AUDITOR]))
    assert not auditor.subject and auditor.no_subject == sends.NO_SUBJECT_CLOSED
    assert auditor.reference and auditor.recipients


def test_a_staff_alert_shows_its_subject_only_to_those_it_went_to(monkeypatch):
    from core import browser_ops, health

    class Task:
        pk = 1

    sysadmin = make_member(board=True, roles=[Role.SYSADMIN])
    board = make_member(board=True)
    monkeypatch.setattr(health, "sysadmin_emails", lambda: [sysadmin.email])
    browser_ops._tell_sysadmins(Task(), "A key was asked for", "B")
    assert "A key was asked for" in _seen(sysadmin).subject
    assert _seen(board).no_subject == sends.NO_SUBJECT_BOARD


def test_a_caller_that_held_a_digest_itself_names_everyone_it_was_for():
    told, on_digest = make_member(board=True), make_member(board=True)
    notify.mail_board(
        [told.email], subject="Inspection due", body="B", audience=[told.email, on_digest.email]
    )
    assert "Inspection due" in _seen(on_digest).subject
    assert not _seen(make_member(board=True)).subject


@pytest.mark.parametrize("private", [True, False, None], ids=["private", "open", "held-before"])
def test_a_released_message_keeps_its_marks(private):
    """Review SIR-003/501: "your password was changed", held before launch and
    released later, still keeps no subject; one held by an older version neither."""
    from comms import mailhold_release

    message = EmailMessage("Your password was changed", "B", None, [TO])
    with portal_email.private_mail(bool(private)):
        content = {**mailhold_release._email_content(portal_email.tag(message)), "to": TO}
    if private is None:
        del content["private"]
    assert mailhold_release._send_email(content)
    detail = _detail()
    assert detail.private is (private is not False)
    assert bool(detail.subject) is (private is False)


def test_a_search_and_the_flagged_link_keep_the_dates_and_filters(client):
    board = make_member(board=True)
    day = (timezone.localdate() - datetime.timedelta(days=3)).isoformat()
    send_mail("Pond path closed", "B", None, [TO])
    form = _page(client, board, f"?from={day}&channel=email").split(
        "Search sent email and letters"
    )[1]
    form = form.split("</form>")[0]
    assert f'name="from" value="{day}"' in form and 'name="channel" value="email"' in form
    # Dates nobody chose stay out, so a search still looks back ninety days.
    assert (
        'name="from"'
        not in _page(client, board).split("Search sent email and letters")[1].split("</form>")[0]
    )
    later = timezone.now() + datetime.timedelta(hours=sends.EMAIL_CONFIRM_HOURS + 1)
    import time_machine

    with time_machine.travel(later, tick=False):
        page = _page(client, board, "?q=pond")
    link = page.split('data-testid="sends-flagged"')[0].rsplit('href="', 1)[1]
    assert "q=pond" in link and "show=flagged" in link


# --- 0.171.0 release review ------------------------------------------------------------------


def test_the_auditor_sees_no_subject_of_an_email_that_names_no_record():
    """It may say what the auditor can't see elsewhere, such as who wrote an
    unsigned vendor review (EXP-001, BUG-002)."""
    send_mail("Your review of Lakeview Plumbing was declined", "B", None, [TO])
    assert "Lakeview" in _seen(make_member(board=True)).subject
    auditor = _seen(make_member(roles=[Role.AUDITOR]))
    assert not auditor.subject and auditor.no_subject == sends.NO_SUBJECT_CLOSED
    assert auditor.recipients and "review" not in auditor.about.lower()


def _violation_notice():
    from compliance import services as compliance

    home = LotFactory()
    manager = make_member(roles=[Role.MANAGER])
    mine = make_member(board=True, lots=[home], since=days_ago(400), email=TO)
    case = compliance.report(lot=home, category="trash", description="Bins", actor=manager)
    case = compliance.VIOLATION.apply(case, "send_notice", actor=manager)
    return case, mine, make_member(board=True)


def test_a_document_sent_by_email_is_withheld_on_your_own_matter(client):
    from comms import document_send

    case, mine, other = _violation_notice()
    document_send.send("violation_notice", str(case.pk), channel="email", actor=other)
    with system_access("t"):
        assert OutgoingEmail.objects.get().about == f"document.violation_notice:{case.pk}"
    row = _seen(mine)
    assert row.about == sends.RECUSED_WORDS and not (row.subject or row.to or row.recipients)
    row = _seen(other)
    assert "Violation notice" in row.subject and row.about == "Violation notice"


def test_a_document_sent_on_paper_is_checked_like_its_email():
    from django.apps import apps

    from comms import document_send
    from comms.models import Mailing

    case, _mine, other = _violation_notice()
    document_send.send("violation_notice", str(case.pk), channel="mail", actor=other)
    with system_access("t"):
        mailing = Mailing.objects.get()
    assert sends._send_matter("mailing", str(mailing.pk), {}, apps) == [case]


def test_a_document_that_can_no_longer_be_checked_is_withheld():
    with portal_email.mail_about("document.violation_notice", 999999):
        send_mail("Violation notice", "B", None, [TO])
    assert not _seen(make_member(board=True)).subject


def test_every_board_member_sees_the_recovery_alert_as_sent_to_them():
    from accounts import recovery

    members = [make_member(board=True, email=f"board{n}@example.com") for n in (1, 2)]
    recovery._send_each([m.email for m in members], "Someone asked", "B", board=True)
    rows = sends.withhold(members[0], _rows())
    assert len(rows) == 2 and all("Someone asked" in r.subject for r in rows)


def test_a_filter_leaves_the_dates_empty_until_someone_chooses_them(client):
    """Prefilled dates went along with the next search and cut it to a week."""
    board = make_member(board=True)
    page = _page(client, board, "?channel=email")
    assert 'id="sd-from" type="date" name="from" value=""' in page
    assert 'id="sd-to" type="date" name="to" value=""' in page
    day = (timezone.localdate() - datetime.timedelta(days=3)).isoformat()
    page = _page(client, board, f"?from={day}")
    assert f'id="sd-from" type="date" name="from" value="{day}"' in page


@pytest.mark.parametrize("name", ["sends", "sysadmin_activity", "activity_log"])
def test_newer_never_skips_days_after_a_long_range(client, name):
    """#523: it moved on by the whole range, then showed only a week."""
    client.force_login(make_member(board=True))
    today = timezone.localdate()
    start, end = (today - datetime.timedelta(days=n) for n in (90, 60))
    first = client.get(reverse(name) + f"?from={start}&to={end}")
    newer = client.get(reverse(name) + first.context["newer_url"])
    assert newer.context["start"] == end + datetime.timedelta(days=1)


def _own_words(user, area, pk):
    blank = dict.fromkeys(["to", "by", "service", "reference", "state", "label"], "")
    row = sends.Send("mail", timezone.now(), "Letter", "Letter", about_key=f"{area}:{pk}", **blank)
    return sends.withhold(user, [row])[0].about


def test_a_notice_from_before_a_sale_is_still_judged(monkeypatch):
    """It can't be sent any more, but only those recused lose sight of it."""
    from comms import sendable
    from ledger import services as ledger

    home = LotFactory()
    mine = make_member(board=True, lots=[home], since=days_ago(400))
    other = make_member(board=True)
    case = ledger.open_case(lot=home, actor=other)
    monkeypatch.setattr(sendable, "_sold_since", lambda case: True)
    key = f"{case.pk}-second"
    assert _own_words(other, "document.collection_notice", key) == "Letter"
    assert _own_words(mine, "document.collection_notice", key) == sends.RECUSED_WORDS


def test_a_letter_in_a_combined_mailing_is_checked_like_one_sent_alone():
    from comms import combine, document_send, papermail
    from comms.models import Mailing

    case, mine, other = _violation_notice()
    document_send.send("violation_notice", str(case.pk), channel="mail", actor=other)
    community.record_ownership(  # a home that only gets the letter
        person=PersonFactory(email=""), lot=LotFactory(), start_date=days_ago(30), actor=SYSTEM
    )
    with system_access("t"):
        notice = Mailing.objects.get()
    letter = papermail.create_mailing(
        actor=other,
        defaults=papermail.source_defaults(),
        subject="Pool opening",
        body="Saturday.",
        everyone=True,
        lot_id=None,
        certified=False,
    )
    both = combine.create([notice, letter], actor=other)
    assert len(both.groups) == 2
    assert _own_words(mine, "mailing", both.pk) == sends.RECUSED_WORDS
    assert _own_words(other, "mailing", both.pk) == "Letter"
    assert _own_words(mine, "mailing", letter.pk) == "Letter"
    # Each envelope by what it carries, not the whole mailing (#523).
    with system_access("t"):
        both.refresh_from_db()
    words = [_own_words(mine, "mailing", f"{both.pk}-{n}") for n in range(len(both.groups))]
    carries = [any(p[0] == notice.pk for p in group["parts"]) for group in both.groups]
    assert True in carries and False in carries
    assert words == [sends.RECUSED_WORDS if own else "Letter" for own in carries]
    assert _own_words(mine, "mailing", f"{both.pk}-99") == sends.RECUSED_WORDS  # can't be judged


def test_a_letter_asking_for_an_email_looks_up_its_one_owner():
    """#523: the whole sign-up table was made again for each such letter."""
    from accounts import services as accounts
    from comms import document_send
    from community.models import Person

    people = [PersonFactory(user=None, email="") for _ in range(3)]
    for person in people:
        community.record_ownership(
            person=person, lot=LotFactory(), start_date=days_ago(30), actor=SYSTEM
        )
    asked = people[1]
    assert [r["person"].pk for r in accounts.onboarding_rows(asked.pk)] == [asked.pk]
    assert accounts.email_request_row(asked.pk)["person"].pk == asked.pk
    # Their address came since: nothing more is sent, and whose letter it was is still known.
    with system_access("t"):
        Person.objects.filter(pk=asked.pk).update(email="asked@example.com")
    assert accounts.email_request_row(asked.pk) is None
    spec = {"kind": "email_request", "key": str(asked.pk)}
    assert document_send.matter_of(spec) is None
    assert document_send.record_of(spec).pk == asked.pk


def test_a_collection_letter_on_paper_is_withheld_on_your_own_matter():
    from comms.services import paper_copy_of_case_letter
    from ledger import services as ledger
    from ledger.models import CollectionLetter, LetterKind

    home = LotFactory()
    mine = make_member(board=True, lots=[home], since=days_ago(400))
    other = make_member(board=True)
    case = ledger.open_case(lot=home, actor=other)
    letter = CollectionLetter.objects.create(
        case=case, kind=LetterKind.FIRST, amount_cents=20000, generated_by=other
    )
    mailing = paper_copy_of_case_letter(letter, actor=other)
    assert _own_words(mine, "mailing", mailing.pk) == sends.RECUSED_WORDS
    assert _own_words(other, "mailing", mailing.pk) == "Letter"
