"""D120: documents of a vote, an election or a survey. Library documents
every owner can see or uploaded PDFs (scanned, size-capped) are added while
it is a draft; when voting opens the set is frozen (append-only, hash and
version); a later version changes nothing voters saw; owners only see
documents they may see; the announcement emails list them; pinned versions
are never disposed of."""

import datetime

import pytest
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Person
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.scoping import system_access
from documents import services as documents
from documents.tests.helpers import pdf
from governance import elections, surveys
from governance import services as gov
from governance import vote_documents as vd
from governance.models import FrozenVoteDocument, VoteDocumentFreeze
from governance.tests.helpers import window_kw

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    board = make_member(board=True)
    owner = make_member(lots=[LotFactory()])
    for key, value in (("vote.quorum_percent", "20"), ("vote.pass_percent", "51")):
        community.set_rule(key=key, value=value, citation="Bylaws (test)", actor=board)
    budget = documents.create_document(
        title="2027 budget proposal",
        category="financial",
        visibility="owners",
        file=pdf("budget.pdf"),
        actor=board,
    )
    secret = documents.create_document(
        title="Counsel memo",
        category="other",
        visibility="board",
        file=pdf("memo.pdf"),
        actor=board,
    )
    vote = gov.create_vote(
        title="Repave the entrance",
        kind="formal",
        options=["Yes", "No"],
        closes_at=timezone.now() + datetime.timedelta(days=8),
        actor=board,
    )
    return {"board": board, "owner": owner, "budget": budget, "secret": secret, "vote": vote}


def _upload(name="plan.pdf"):
    data = pdf(name).read()
    return SimpleUploadedFile(name, data, content_type="application/pdf")


def test_documents_are_frozen_with_hash_and_version_when_voting_opens(
    w, client, django_capture_on_commit_callbacks
):
    vote = w["vote"]
    vd.add_library(vote, document=w["budget"], actor=w["board"])
    vd.add_upload(vote, upload=_upload(), title="Paving plan", actor=w["board"])
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        gov.open_vote(vote, actor=w["board"], **window_kw())
    record = vd.frozen(vote)
    assert record.count == 2 and len(record.manifest_sha256) == 64 and vd.verify(record)
    items = list(record.items.all())
    assert items[0].version == w["budget"].current_version and items[0].sha256
    event = AuditEvent.objects.get(action="vote.documents_frozen")
    assert event.metadata == {"kind": "vote", "count": 2, "sha256": record.manifest_sha256}
    # The announcement email lists them (titles and the page link only).
    body = next(m.body for m in mail.outbox if m.to == [w["owner"].email])
    assert "2027 budget proposal" in body and "Paving plan" in body
    assert reverse("vote_detail", args=[vote.pk]) in body
    # Fixed: nothing can be added or removed, the records are append-only.
    with pytest.raises(vd.VoteDocumentError):
        vd.add_upload(vote, upload=_upload("late.pdf"), title="Late", actor=w["board"])
    for row in (record, items[0]):
        with pytest.raises(AppendOnlyError):
            row.save()
        with pytest.raises(AppendOnlyError):
            row.delete()
    # A later version of the library document changes nothing voters saw.
    pinned = items[0].version
    documents.add_version(w["budget"], file=pdf("budget-v2.pdf"), actor=w["board"])
    client.force_login(w["owner"])
    page = client.get(reverse("vote_detail", args=[vote.pk])).content.decode()
    assert "2027 budget proposal" in page and "version 1" in page
    response = client.get(reverse("vote_document_file", args=[vote.pk, items[0].pk]))
    assert response.status_code == 200
    assert b"".join(response.streaming_content) == pinned.file.open("rb").read()
    assert client.get(reverse("vote_document_file", args=[vote.pk, items[1].pk])).status_code == 200


def test_only_documents_every_owner_may_see_can_be_linked(w):
    with pytest.raises(vd.VoteDocumentError):
        vd.add_library(w["vote"], document=w["secret"], actor=w["board"])


def test_owners_see_only_documents_they_may_see(w, client):
    """A document whose library visibility later narrows is left out for
    owners on the vote page and its file is 404."""
    from documents.models import Document

    vote = w["vote"]
    vd.add_library(vote, document=w["budget"], actor=w["board"])
    gov.open_vote(vote, actor=w["board"], **window_kw())
    item = vd.frozen(vote).items.get()
    Document.objects.unscoped("t").filter(pk=w["budget"].pk).update(visibility="board")
    client.force_login(w["owner"])
    page = client.get(reverse("vote_detail", args=[vote.pk])).content.decode()
    assert "2027 budget proposal" not in page
    assert client.get(reverse("vote_document_file", args=[vote.pk, item.pk])).status_code == 404
    client.force_login(w["board"])
    assert client.get(reverse("vote_document_file", args=[vote.pk, item.pk])).status_code == 200


def test_uploads_are_pdf_only_and_size_capped(w, monkeypatch):
    with pytest.raises(vd.VoteDocumentError):
        vd.add_upload(
            w["vote"],
            upload=SimpleUploadedFile("x.png", b"\x89PNG\r\n\x1a\n" + b"0" * 64, "image/png"),
            title="Picture",
            actor=w["board"],
        )
    monkeypatch.setattr(vd, "MAX_BYTES", 10)
    with pytest.raises(vd.VoteDocumentError, match="at most"):
        vd.add_upload(w["vote"], upload=_upload(), title="Big", actor=w["board"])


def test_only_the_board_manages_documents(w, client):
    from django.core.exceptions import PermissionDenied

    with pytest.raises(PermissionDenied):
        vd.add_library(w["vote"], document=w["budget"], actor=w["owner"])
    client.force_login(w["owner"])
    response = client.post(
        reverse("vote_documents", args=[w["vote"].pk]),
        {"action": "library", "document": w["budget"].pk},
    )
    assert response.status_code == 403
    client.force_login(w["board"])
    client.post(
        reverse("vote_documents", args=[w["vote"].pk]),
        {"action": "library", "document": w["budget"].pk},
    )
    assert vd.for_page(w["vote"], w["board"])["vote_documents"][0]["title"] == (
        "2027 budget proposal"
    )
    # Drafts and their working list are invisible to owners.
    assert vd.for_page(w["vote"], w["owner"])["vote_documents"] == []


def test_election_and_survey_freeze_and_email_their_documents(
    w, django_capture_on_commit_callbacks
):
    board, owner = w["board"], w["owner"]
    election = elections.create_election(title="2027 election", seats=1, actor=board)
    vd.add_upload(election, upload=_upload("bios.pdf"), title="Candidate statements", actor=board)
    with system_access("t"):
        person = Person.objects.get(user=owner)
    elections.nominate(election, person=person, actor=owner)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        elections.open_voting(election, actor=board, **window_kw())
    assert vd.frozen(election).count == 1
    assert any("Candidate statements" in m.body for m in mail.outbox)
    today = timezone.localdate()
    survey = surveys.create_survey(
        title="Pool hours",
        opens_on=today,
        closes_on=today + datetime.timedelta(days=10),
        actor=board,
    )
    surveys.add_question(survey, kind="text", prompt="Your view?", actor=board)
    vd.add_library(survey, document=w["budget"], actor=board)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        surveys.open_survey(survey, notify=True, actor=board)
    assert vd.frozen(survey).count == 1
    assert any("2027 budget proposal" in m.body for m in mail.outbox)
    assert VoteDocumentFreeze.objects.count() == 2 and FrozenVoteDocument.objects.count() == 2


def test_pinned_versions_are_never_disposed_of(w):
    from documents import retention

    today = timezone.localdate()
    old = documents.create_document(
        title="2015 audit",
        category="financial",
        visibility="owners",
        file=pdf("audit.pdf"),
        dated_on=today.replace(year=today.year - 10),
        actor=w["board"],
    )
    assert any(d.document.pk == old.pk for d in retention.due())
    vd.add_library(w["vote"], document=old, actor=w["board"])
    gov.open_vote(w["vote"], actor=w["board"], **window_kw())
    assert not any(d.document.pk == old.pk for d in retention.due())
