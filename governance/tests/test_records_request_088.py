"""Records requests (owner 2026-12-08, 0.88.0): who it comes from, the steps in
one row, portal documents shared with the requester, and the emails."""

import pytest
from django.core import mail
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.scoping import system_access
from documents import services as docs
from documents.models import RecordsRequestDocument
from documents.tests.helpers import pdf
from governance import services
from governance.models import RecordsRequest

pytestmark = pytest.mark.django_db


@pytest.fixture
def w(django_capture_on_commit_callbacks):
    board = make_member(board=True, email="board.one@example.com")
    board2 = make_member(board=True, email="board.two@example.com")
    manager = make_member(roles=[Role.MANAGER], email="manager@example.com")
    lot = LotFactory()
    owner = make_member(lots=[lot], email="asker@example.com")
    other_lot = LotFactory()
    other = make_member(lots=[other_lot], email="other@example.com")

    def doc(title, visibility="owners", lot=None):
        return docs.create_document(
            title=title,
            category="financial",
            visibility=visibility,
            lot=lot,
            file=pdf(f"{title}.pdf"),
            actor=board,
        )

    with django_capture_on_commit_callbacks(execute=True):
        req = services.submit_records_request(description="The 2025 audit", actor=owner)
    return {
        "board": board,
        "board2": board2,
        "manager": manager,
        "owner": owner,
        "other": other,
        "lot": lot,
        "other_lot": other_lot,
        "req": req,
        "doc": doc,
        "capture": django_capture_on_commit_callbacks,
    }


def _state(w):
    with system_access("test"):
        return RecordsRequest.objects.get(pk=w["req"].pk).state


def _events(action):
    return list(AuditEvent.objects.filter(action=action))


# --- Who it comes from ------------------------------------------------------------------


def test_staff_see_the_requesters_name_and_home_the_requester_sees_neither(client, w):
    name = w["owner"].person.display_name
    client.force_login(w["manager"])
    page = client.get(reverse("records_request_detail", args=[w["req"].pk])).content.decode()
    assert 'data-testid="records-requester"' in page and name in page
    assert w["lot"].label in page
    client.force_login(w["owner"])
    page = client.get(reverse("records_request_detail", args=[w["req"].pk])).content.decode()
    assert 'data-testid="records-requester"' not in page
    assert 'data-testid="records-actions"' not in page


def test_another_owner_gets_404_on_the_page_and_the_share_form(client, w):
    client.force_login(w["other"])
    assert client.get(reverse("records_request_detail", args=[w["req"].pk])).status_code == 404
    doc = w["doc"]("Budget 2026")
    response = client.post(
        reverse("records_request_share", args=[w["req"].pk]), {"document": doc.pk}
    )
    assert response.status_code == 404
    assert not RecordsRequestDocument.objects.exists()


def test_the_steps_are_one_row_with_a_box_only_for_deny_and_unshared_fulfil(client, w):
    client.force_login(w["board"])
    page = client.get(reverse("records_request_detail", args=[w["req"].pk])).content.decode()
    row = page.split('data-testid="records-actions"', 1)[1].split("</section>", 1)[0]
    assert row.count("<textarea") == 2  # Mark fulfilled (nothing shared yet) and Deny
    assert 'data-testid="wf-step-acknowledge"' in row and "Note" not in row.split("Mark")[0]
    doc = w["doc"]("Audit 2025")
    services.share_document(w["req"], doc, actor=w["board"])
    page = client.get(reverse("records_request_detail", args=[w["req"].pk])).content.decode()
    row = page.split('data-testid="records-actions"', 1)[1].split("</section>", 1)[0]
    assert row.count("<textarea") == 1  # only Deny once a document is shared


# --- Sharing documents --------------------------------------------------------------------


def test_only_documents_the_requester_can_open_are_offered_and_shared(w):
    open_doc = w["doc"]("Audit 2025")
    board_only = w["doc"]("Legal opinion", visibility="board")
    their_home = w["doc"]("Their survey", visibility="lot", lot=w["lot"])
    another_home = w["doc"]("Another survey", visibility="lot", lot=w["other_lot"])
    offered = {d.pk for d in services.shareable_documents(w["req"], w["board"])}
    assert open_doc.pk in offered and their_home.pk in offered
    assert board_only.pk not in offered and another_home.pk not in offered
    for refused in (board_only, another_home):
        with pytest.raises(services.GovernanceError, match="can already open"):
            services.share_document(w["req"], refused, actor=w["board"])
    assert not RecordsRequestDocument.objects.exists()


def test_sharing_and_taking_back_are_append_only_and_audited(client, w):
    doc = w["doc"]("Audit 2025")
    client.force_login(w["manager"])
    response = client.post(
        reverse("records_request_share", args=[w["req"].pk]), {"document": doc.pk}
    )
    assert response.status_code == 302
    assert services.shared_document_ids(w["req"]) == [doc.pk]
    (event,) = _events("records_request.document_shared")
    assert event.actor_id == w["manager"].pk
    assert event.metadata == {"object_id": w["req"].pk, "document_id": doc.pk}
    client.post(reverse("records_request_share", args=[w["req"].pk]), {"remove": doc.pk})
    assert services.shared_document_ids(w["req"]) == []
    assert len(_events("records_request.document_unshared")) == 1
    rows = list(RecordsRequestDocument.objects.order_by("id"))
    assert [r.action for r in rows] == ["linked", "removed"]
    with pytest.raises(AppendOnlyError):
        rows[0].delete()
    with pytest.raises(AppendOnlyError):
        RecordsRequestDocument.objects.filter(pk=rows[0].pk).update(action="removed")


def test_the_requester_sees_what_was_shared_and_opens_it(client, w):
    doc = w["doc"]("Audit 2025")
    services.share_document(w["req"], doc, actor=w["board"])
    client.force_login(w["owner"])
    page = client.get(reverse("records_request_detail", args=[w["req"].pk])).content.decode()
    assert "Documents shared with you" in page
    assert reverse("document_detail", args=[doc.pk]) in page
    assert client.get(reverse("document_detail", args=[doc.pk])).status_code == 200


def test_owners_and_the_auditor_cannot_share(w):
    doc = w["doc"]("Audit 2025")
    auditor = make_member(roles=[Role.AUDITOR])
    for who in (w["owner"], w["other"], auditor):
        with pytest.raises(Exception):  # noqa: B017 - PermissionDenied
            services.share_document(w["req"], doc, actor=who)
    assert not RecordsRequestDocument.objects.exists()


def test_a_board_member_cannot_share_on_their_own_households_request(w):
    seller = make_member(board=True, lots=[LotFactory()])
    w = {**w, "board": seller}
    with w["capture"](execute=True):
        own = services.submit_records_request(description="Minutes", actor=w["board"])
    doc = w["doc"]("Minutes 2025")
    with pytest.raises(services.GovernanceError):
        services.share_document(own, doc, actor=w["board"])
    assert not RecordsRequestDocument.objects.exists()
    refusal = AuditEvent.objects.filter(outcome="denied", actor=w["board"]).latest("id")
    assert refusal.metadata["area"] == "records_request"
    services.share_document(own, doc, actor=w["board2"])  # another board member may
    assert services.shared_document_ids(own) == [doc.pk]


def test_nothing_is_shared_once_the_request_is_closed(w):
    doc = w["doc"]("Audit 2025")
    services.take_records_step(w["req"], "deny", actor=w["board"], note="Privileged")
    with pytest.raises(services.GovernanceError, match="open"):
        services.share_document(w["req"], doc, actor=w["board"])


# --- Steps and emails ---------------------------------------------------------------------


def test_staff_are_told_a_request_arrived_with_its_deadline_not_the_asker(w):
    to = sorted(a for m in mail.outbox for a in m.to)
    assert to == ["board.one@example.com", "board.two@example.com", "manager@example.com"]
    assert all("[Board]" in m.subject and "Records request" in m.subject for m in mail.outbox)
    assert reverse("records_request_detail", args=[w["req"].pk]) in mail.outbox[0].body


def test_fulfilling_needs_a_note_only_when_nothing_is_shared(w):
    with pytest.raises(services.GovernanceError, match="Share the documents first"):
        services.take_records_step(w["req"], "fulfil", actor=w["manager"])
    assert _state(w) == "submitted"
    doc = w["doc"]("Audit 2025")
    services.share_document(w["req"], doc, actor=w["manager"])
    mail.outbox.clear()
    with w["capture"](execute=True):
        services.take_records_step(w["req"], "fulfil", actor=w["manager"])
    assert _state(w) == "fulfilled"
    (message,) = mail.outbox
    assert message.to == ["asker@example.com"]
    assert "Audit 2025" in message.body
    assert reverse("document_detail", args=[doc.pk]) in message.body


def test_fulfilled_without_documents_says_how(w):
    mail.outbox.clear()
    with w["capture"](execute=True):
        services.take_records_step(
            w["req"], "fulfil", actor=w["board"], note="Inspected at the clubhouse on Dec 9"
        )
    (message,) = mail.outbox
    assert "Inspected at the clubhouse on Dec 9" in message.body


def test_acknowledging_and_denying_email_the_requester(w):
    mail.outbox.clear()
    with w["capture"](execute=True):
        services.take_records_step(w["req"], "acknowledge", actor=w["board"])
    (ack,) = mail.outbox
    assert ack.to == ["asker@example.com"] and "received" in ack.subject
    with pytest.raises(Exception, match="note"):
        services.take_records_step(w["req"], "deny", actor=w["board"])
    mail.outbox.clear()
    with w["capture"](execute=True):
        services.take_records_step(w["req"], "deny", actor=w["board"], note="Attorney-client")
    (denied,) = mail.outbox
    assert "Attorney-client" in denied.body


def test_the_page_action_takes_the_step(client, w):
    client.force_login(w["manager"])
    response = client.post(reverse("records_request_action", args=[w["req"].pk, "acknowledge"]))
    assert response.status_code == 302
    assert _state(w) == "in_progress"
    client.post(reverse("records_request_action", args=[w["req"].pk, "fulfil"]))
    assert _state(w) == "in_progress"  # nothing shared: it needs a note


def test_the_deadline_is_unchanged(w):
    from community import services as community

    community.set_rule(
        key="records.response_days", value="30", citation="68 Pa.C.S. § 5316", actor=w["board"]
    )
    with w["capture"](execute=True):
        req = services.submit_records_request(description="Ledger", actor=w["other"])
    from datetime import timedelta

    from django.utils import timezone

    assert req.due_on == timezone.localdate() + timedelta(days=30)


# --- 0.88.0 security review, part 2 (R-L1, R-L2, R-N1) ---------------------------------------


def test_the_fulfilled_email_lists_only_documents_the_requester_may_still_open(w):
    """R-L1: a shared document archived before the request is fulfilled is
    left out of the email (the requester could not open it)."""
    kept = w["doc"]("Audit 2025")
    gone = w["doc"]("Budget 2024")
    for d in (kept, gone):
        services.share_document(w["req"], d, actor=w["board"])
    docs.set_archived(gone, archived=True, actor=w["board"])
    mail.outbox.clear()
    with w["capture"](execute=True):
        services.take_records_step(w["req"], "fulfil", actor=w["board"])
    (message,) = mail.outbox
    assert "Audit 2025" in message.body and "Budget 2024" not in message.body


def test_a_requester_with_no_current_home_or_role_is_offered_nothing(w):
    """R-L2: a former owner (ownership ended) is offered no document."""
    from community.models import Ownership
    from community.tests.factories import days_ago

    w["doc"]("Audit 2025")
    assert services.shareable_documents(w["req"], w["board"])
    with system_access("test"):
        Ownership.objects.filter(person=w["owner"].person).update(end_date=days_ago(1))
    assert not services.documents_requester_may_open(w["req"]).exists()
    assert services.shareable_documents(w["req"], w["board"]) == []


def test_fulfil_checks_the_permission_before_the_note(w):
    """R-N1: someone without records_request.manage is refused for that,
    not told to add a note; nothing changes."""
    from django.core.exceptions import PermissionDenied

    with pytest.raises(PermissionDenied):
        services.take_records_step(w["req"], "fulfil", actor=w["other"])
    assert _state(w) == "submitted"
