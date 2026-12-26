"""Catch-up #616: what the reviews of emailed documents (0.181.0) left. Fictional data only."""
# ruff: noqa: F811 (the Inbox pages' own fixtures are imported)

from __future__ import annotations

import datetime

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from comms import inbox, inbox_documents, inbox_receive, inbox_ui
from comms.models import (
    InboundAttachment,
    InboundEmail,
    InboxActionKind,
    InboxAuth,
    InboxHold,
    InboxTopicAddress,
    InboxTopicKind,
)
from comms.tests.test_inbox_documents import (
    ARC,
    BILL,
    Reader,
    ai_on,  # noqa: F401
    attach,
    bill_mail,
    bills_topic,  # noqa: F401
    opened_bill,
    rows,
    vendor,  # noqa: F401
)
from comms.tests.test_inbox_ui import inbox_on, mail, world  # noqa: F401
from community import privacy_policy
from core.scoping import system_access
from documents import add_document as adding
from documents import add_places
from documents.models import AddedDocument, InsurancePolicy, ScanResult
from documents.tests.helpers import real_pdf
from governance import amendment_paper
from governance.tests.test_amendment_paper import amendment_world, pw  # noqa: F401
from governance.tests.test_catch_up_part37 import seats  # noqa: F401
from governance.tests.test_catch_up_part38 import _attached
from governance.tests.test_vote_record import board  # noqa: F401
from operations import bills
from operations.models import BillReading, DeclarationsReading
from operations.tests.test_bills import bill_pdf

pytestmark = pytest.mark.django_db

POLICY = {"kind": "insurance_policy", "confidence": 95}


def _with_paper(paper, topic=None, **kw):
    """An email with the same file as a paper of the library."""
    email = mail(topic=topic, hold=InboxHold.TOPIC, **kw) if topic else mail(**kw)
    with system_access("t"):
        same = InboundAttachment(
            email=email, original_filename="letter.pdf", content_type="application/pdf"
        )
        same.size, same.sha256 = 10, paper.current_version.sha256
        same.scan_result = ScanResult.CLEAN
        same.save()
    return email, same


# --- A private matter's papers -------------------------------------------------------------------


def test_a_reviewer_reads_no_email_with_a_paper_of_their_own_matter(seats, world, monkeypatch):
    """The ARC address too, and whichever way the list of emails is asked for."""
    from documents import models as docs

    _item, paper = _attached(seats)
    topic = world["arc_topic"]
    email, _same = _with_paper(paper, topic, subject="Fictional fence")
    other = mail(topic=topic, hold=InboxHold.TOPIC, subject="Fictional deck")
    own, real = world["arc"], docs.own_item_document_ids

    def seen(user):
        return set(InboundEmail.objects.for_user(user).values_list("pk", flat=True))

    assert email.pk not in seen(own) and other.pk in seen(own)  # they read no private paper
    # Someone who reads private papers, but not those of their own matter.
    from core import policy

    can = policy.can
    monkeypatch.setattr(
        policy, "can", lambda u, p, *a, **k: p == "meeting.view_executive" or can(u, p, *a, **k)
    )
    assert email.pk in seen(own)
    monkeypatch.setattr(
        docs, "own_item_document_ids", lambda u: [paper.pk] if u == own else real(u)
    )
    assert seen(own) == {other.pk}


def test_a_bill_of_ones_own_private_matter_is_closed_too(seats, world, bills_topic, monkeypatch):
    """Point 20: the bill read from the paper, its page, the lists and My items."""
    monkeypatch.setattr(bills, "ai_ready", lambda: False)
    _item, paper = _attached(seats)
    file = paper.current_version
    email, _same = _with_paper(paper, bills_topic)
    with file.file.open("rb") as handle:
        upload = SimpleUploadedFile("letter.pdf", handle.read(), content_type="application/pdf")
    reading = bills.upload(upload, actor=seats[0], email_id=email.pk)
    assert reading in bills.open_for(seats[0])
    assert reading not in bills.open_for(seats[2])
    assert bills.for_user(reading.pk, seats[0]) and bills.for_user(reading.pk, seats[2]) is None
    assert bills.my_items(seats[0]) and not bills.my_items(seats[2])
    # The same file entered again: both are warned, one gets no link to it.
    links = [
        bills.possible_duplicates(
            vendor=None, number="", amount_cents=None, sha256=file.sha256, user=user
        )[0].url
        for user in (seats[0], seats[2])
    ]
    assert links[0] and not links[1]


# --- What is read, and how much -------------------------------------------------------------------


def test_an_email_is_read_whole_or_not_at_all(world, bills_topic, monkeypatch):
    monkeypatch.setattr(inbox_documents, "SENDER_LIMIT", 2)
    kw = {"sender": "a@any.example", "auth": InboxAuth.NOT_CHECKED}
    big, _ = bill_mail(bills_topic, **kw)
    for n in range(2):
        attach(big, bill_pdf(f"No {n}"), name=f"{n}.pdf")
    small, _ = bill_mail(bills_topic, **kw)
    read = Reader(BILL)
    inbox_documents.read_new(reader=read)
    assert not rows(big) and len(rows(small)) == 1 and len(read.sent) == 1


def test_mail_that_waited_long_still_gets_its_retries(world, bills_topic):
    from core import ai

    cache.clear()
    email, _ = bill_mail(bills_topic)
    later = timezone.now() + datetime.timedelta(hours=20)
    InboxTopicAddress.objects.filter(pk=bills_topic.pk).update(
        read_since=timezone.now() - datetime.timedelta(days=1)
    )
    inbox_documents.read_new(now=later, reader=Reader(ai.AIError("Busy.", 503)))
    assert not rows(email)  # its first try only now: not given up on
    soon = later + datetime.timedelta(minutes=10)
    inbox_documents.read_new(now=soon, reader=Reader(BILL))
    assert [r.kind for r in rows(email)] == ["bill"]


@pytest.mark.parametrize(
    ("words", "sent"),
    [
        ("Lawn service at the front entrance, total $95.00. " * 5, True),
        ("My ballot is on the other page. " * 8, False),
        ("Scanned with CamScanner", False),
        (None, False),
    ],
)
def test_a_scan_that_may_be_a_ballot_waits_for_a_person(pw, inbox_on, monkeypatch, words, sent):
    """While paper ballots are out: a scan without words or a code could be a blurred one."""
    topic = InboxTopicAddress.objects.create(
        local_part="late",
        kind=InboxTopicKind.BILLS,
        read_since=timezone.now() - datetime.timedelta(days=1),
    )
    monkeypatch.setattr(inbox_documents, "_share_left", lambda: True)
    assert amendment_paper.paper_out()
    email = mail(topic=topic, hold=InboxHold.TOPIC, subject="Attached")
    attach(email, bill_pdf(words) if words else None)
    read = Reader(BILL)
    inbox_documents.read_new(reader=read)
    (row,) = rows(email)
    if sent:
        assert read.sent and row.kind == "bill"
    else:
        assert not read.sent and row.note == inbox_documents.MAYBE_BALLOT


def test_no_paper_ballot_out_keeps_nothing_waiting(world, bills_topic):
    assert not amendment_paper.paper_out()
    email, _ = bill_mail(bills_topic)  # a page without words
    inbox_documents.read_new(reader=Reader(BILL))
    assert [r.kind for r in rows(email)] == ["bill"]


# --- Opened as something it isn't, deleted, double presses --------------------------------


def _as_policy(email, att, actor):
    inbox_documents.use(email, str(att.pk), actor=actor)
    copy = AddedDocument.objects.latest("pk")
    add_places.open_place(copy, "new", actor=actor)
    copy.refresh_from_db()
    return copy


def test_a_page_that_is_no_policy_can_be_opened_as_something_else(
    client, world, bills_topic, monkeypatch
):
    monkeypatch.setattr("operations.declarations.ai_ready", lambda: False)
    email, att = bill_mail(bills_topic)
    inbox_documents.read_email(email, reader=Reader(POLICY))
    copy = _as_policy(email, att, world["board"])
    reading = DeclarationsReading.objects.get(pk=copy.filed_id)
    (row,) = inbox_documents.rows_for(email, world["board"])
    assert row.started and row.let_go == copy.pk
    (theirs,) = inbox_documents.rows_for(email, world["manager"])
    assert theirs.let_go is None
    with pytest.raises(Http404):
        inbox_documents.not_a_policy(email, copy.pk, actor=world["manager"])
    for wrong in ("", "x", "9" * 30):
        with pytest.raises(Http404):
            inbox_documents.not_a_policy(email, wrong, actor=world["board"])
    client.force_login(world["board"])
    page = client.get(reverse("inbox_email", args=[email.pk])).content.decode()
    assert "document-not-policy" in page
    client.post(reverse("inbox_use", args=[email.pk]), {"not_policy": copy.pk})
    (row,) = inbox_documents.rows_for(email, world["board"])
    assert not row.started and row.let_go is None
    with pytest.raises(adding.AddError, match="isn't a policy"), adding.saving(reading):
        pass
    assert inbox_documents.use(email, str(att.pk), actor=world["board"])
    with pytest.raises(adding.AddError, match="already"):
        adding.let_go(copy, actor=world["board"])


def test_an_email_with_an_open_bill_is_not_deleted_as_junk(world, bills_topic, monkeypatch):
    email, _ = bill_mail(bills_topic)
    monkeypatch.setattr(inbox_receive, "deletable", lambda email: True)
    opened_bill(email, world["board"], monkeypatch)
    assert adding.being_filed(email.pk)
    with pytest.raises(inbox.InboxError, match="set it aside first"):
        inbox_receive.delete_junk(email, world["board"])
    bills.set_aside(BillReading.objects.get(), actor=world["board"])
    assert not adding.being_filed(email.pk)
    assert inbox_receive.delete_junk(email, world["board"]).kind == InboxActionKind.DELETE_JUNK


def test_no_copy_is_made_of_an_email_deleted_meanwhile(world, bills_topic, monkeypatch):
    email, att = bill_mail(bills_topic)
    monkeypatch.setattr(inbox_documents, "deleted", lambda pk: True)
    with pytest.raises(inbox_documents.DocumentsError):
        inbox_documents.use(email, str(att.pk), actor=world["board"])
    assert not AddedDocument.objects.exists()


def test_a_double_press_records_one_policy(client, world):
    client.force_login(world["board"])
    page = client.get(reverse("renewal_policy_new"))
    key = page.context["run_key"]
    assert f'value="{key}"' in page.content.decode()
    form = {
        "run_key": key,
        "kind": "property",
        "carrier": "Fictional Mutual",
        "coverage_cents": "750,000",
        "starts_on": "2026-07-01",
        "ends_on": "2027-07-01",
    }
    wrong = client.post(reverse("renewal_policy_new"), {**form, "carrier": ""})
    assert wrong.status_code == 200  # a refused form can be sent again
    for _ in range(2):
        page = client.post(reverse("renewal_policy_new"), form, follow=True)
    assert "already recorded" in page.content.decode()
    assert InsurancePolicy.objects.count() == 1
    # Back, and another policy typed in the same form.
    client.post(reverse("renewal_policy_new"), {**form, "carrier": "Another Mutual"})
    assert InsurancePolicy.objects.count() == 2


def test_another_page_of_the_same_name_and_size_is_another_press(client, world, monkeypatch):
    from documents import renewals

    page = real_pdf().read()
    one, two = page + b"%one", page + b"%two"
    client.force_login(world["board"])
    made = []

    def record(**kw):
        made.append(kw["file"].read())
        raise renewals.RenewalError("Not now")

    real = renewals.record_policy
    form = {"run_key": "k1", "kind": "property", "carrier": "Fictional Mutual"}
    form |= {"coverage_cents": "750,000", "starts_on": "2026-07-01", "ends_on": "2027-07-01"}

    def press(inside):
        sent = SimpleUploadedFile("page.pdf", inside, content_type="application/pdf")
        return client.post(reverse("renewal_policy_new"), {**form, "file": sent}, follow=True)

    monkeypatch.setattr(renewals, "record_policy", record)
    press(one)
    assert made == [one]  # still read whole after it was compared
    monkeypatch.setattr(renewals, "record_policy", real)
    press(one)
    assert "already recorded" in press(one).content.decode()
    assert "already recorded" not in press(two).content.decode()
    assert InsurancePolicy.objects.count() == 2


def test_a_renewal_cut_off_while_it_is_read_opens_the_same_form(world, bills_topic, monkeypatch):
    from documents import renewals

    old = renewals.record_policy(
        kind="property",
        carrier="Fictional Mutual",
        coverage_cents=75_000_000,
        starts_on=datetime.date(2025, 7, 1),
        ends_on=datetime.date(2026, 7, 1),
        actor=world["board"],
    )
    email, att = bill_mail(bills_topic)
    inbox_documents.read_email(email, reader=Reader(POLICY))
    inbox_documents.use(email, str(att.pk), actor=world["board"])
    copy = AddedDocument.objects.latest("pk")

    def cut_off(att):
        raise KeyboardInterrupt

    monkeypatch.setattr("operations.declarations._scan_clean", cut_off)
    with pytest.raises(KeyboardInterrupt):
        add_places.open_place(copy, str(old.pk), actor=world["board"])
    assert DeclarationsReading.objects.get().renews_id == old.pk


def test_going_on_with_a_renewal_opens_the_same_form(world, bills_topic, monkeypatch):
    from documents import renewals

    monkeypatch.setattr("operations.declarations.ai_ready", lambda: False)
    old = renewals.record_policy(
        kind="property",
        carrier="Fictional Mutual",
        coverage_cents=75_000_000,
        starts_on=datetime.date(2025, 7, 1),
        ends_on=datetime.date(2026, 7, 1),
        actor=world["board"],
    )
    email, att = bill_mail(bills_topic)
    inbox_documents.read_email(email, reader=Reader(POLICY))
    inbox_documents.use(email, str(att.pk), actor=world["board"])
    copy = AddedDocument.objects.latest("pk")
    url = add_places.open_place(copy, str(old.pk), actor=world["board"])
    assert f"renews={old.pk}" in url
    assert DeclarationsReading.objects.get().renews_id == old.pk
    copy.refresh_from_db()
    assert adding.started_page(copy) == url


def test_a_suggestion_the_file_type_does_not_fit_says_so(world, bills_topic):
    email, _ = bill_mail(bills_topic)
    inbox_documents.read_email(email, reader=Reader(BILL))
    (row,) = inbox_documents.rows_for(email, world["board"])
    assert row.takes and row.button == row.place.button
    row.takes = False
    assert row.button == "Choose what it is"


# --- Smaller ones -------------------------------------------


def test_a_task_made_from_an_email_links_to_it(client, world):
    from operations import services

    made = services.create_task(title="Fictional errand", actor=world["board"])
    url = inbox_ui.item_url("task", made.pk)
    assert url.endswith(f"#task-{made.pk}")
    client.force_login(world["board"])
    assert f'id="task-{made.pk}"' in client.get(url).content.decode()
    assert inbox_documents.ITEM_KINDS["operations.boardtask"] == "task"


def test_the_policy_says_older_email_can_still_be_read(world, monkeypatch):
    monkeypatch.setattr("comms.inbox_reader.active", lambda: False)
    assert privacy_policy._emails_read() == ""
    mail(subject="Fictional question")
    assert "when the board asks it to" in privacy_policy._emails_read()


def test_a_managers_to_do_leaves_out_a_request_only_the_board_may_take(client, world):
    from arc import services as arc
    from arc.models import ArcRequest
    from core import policy

    added = adding.upload(real_pdf(), actor=world["manager"], by_hand=True)
    AddedDocument.objects.filter(pk=added.pk).update(state="reading", by_hand=False)
    adding.read(added.pk, actor=world["manager"], reader=lambda **sent: ARC)
    from arc.models import ArcProjectType

    ArcProjectType.objects.get_or_create(name="Fence")
    client.force_login(world["manager"])
    r = client.post(reverse("added_document", args=[added.pk]), {"action": "open", "place": "arc"})
    owner = world["person_a"]
    owner.display_name = "Pat Owner"
    owner.save()
    data = {
        "added": added.pk,
        "lot": world["lot_a"].label,
        "person": owner.pk,
        "title": "Cedar fence",
        "project_type": "Fence",
        "description": "A fence.",
        "checked": "on",
    }
    client.post(r.url, data)
    req = ArcRequest.objects.unscoped("test").get()
    assert arc._made_by_staff(req) and arc.intake_role(req) != policy.MANAGER


# --- A neighbor's email about a board member's own home (#703) --------------------------------


def _filed_as_note(kind, email, lot, owner):
    """``email`` as an internal note on a ``kind`` about ``lot``."""
    from arc.models import ArcRequest
    from comms.models import ThreadMessage
    from community.tests.factories import make_member
    from compliance.models import Violation
    from operations.models import OwnerRequest

    someone = make_member()
    with system_access("t"):
        if kind == "violation":
            subject = Violation.objects.create(
                lot=lot, category="other", description="Fence", reported_by=someone
            )
        elif kind == "arc":
            subject = ArcRequest.objects.create(lot=lot, applicant=owner, title="Shed")
        else:
            subject = OwnerRequest.objects.create(
                lot=lot,
                requested_by=someone,
                request_type="other",
                subject="Noise",
                description="x",
            )
        ThreadMessage.objects.create(
            subject_kind=kind,
            subject_id=subject.pk,
            body=email.text,
            internal=True,
            inbound_email=email,
        )


@pytest.mark.parametrize("kind", ["violation", "arc", "request"])
def test_a_neighbors_email_about_ones_own_home_is_not_in_ones_inbox(client, world, kind):
    from community.tests.factories import LotFactory, make_member

    lot = LotFactory(street_address="3 Charlie Way")
    own = make_member(board=True, lots=[lot])
    with system_access("t"):
        owner = own.person
    email = mail(sender="neighbor@else.example", text="Their fence leans over my yard")
    other = mail(sender="writer@else.example", text="About another home")
    paper = attach(email)
    _filed_as_note(kind, email, lot, owner)
    _filed_as_note(kind, other, world["lot_a"], world["person_a"])
    pages = [reverse("inbox") + "?view=all", reverse("inbox_email", args=[email.pk])]
    file = reverse("inbox_attachment", args=[email.pk, paper.pk])
    client.force_login(own)
    listed = client.get(pages[0]).content.decode()
    assert "neighbor@else.example" not in listed and "leans over" not in listed
    assert "writer@else.example" in listed
    assert client.get(pages[1]).status_code == 404 and client.get(file).status_code == 404
    # Nor a bill someone opened from it.
    reading = bills.upload(bill_pdf(), actor=world["board"], email_id=email.pk)
    assert reading not in bills.open_for(own) and bills.for_user(reading.pk, own) is None
    assert bills.for_user(reading.pk, world["board"]) and reading in bills.open_for(world["board"])
    client.force_login(world["board"])  # everyone else on the board reads it as before
    assert "neighbor@else.example" in client.get(pages[0]).content.decode()
    assert client.get(pages[1]).status_code == 200
