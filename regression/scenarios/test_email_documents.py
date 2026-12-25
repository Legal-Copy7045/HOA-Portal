"""Persona scenarios for documents by email (D-EMAIL-DOC): a bill in the Inbox
is a suggestion; the board and the manager open its form, nobody else."""

import pytest
from django.core.files.base import ContentFile
from django.urls import reverse

from comms import inbox_documents
from comms.models import InboundAttachment, InboundReading, InboxTopicAddress, InboxTopicKind
from comms.tests.test_inbox_ui import mail
from documents.models import AddedDocument, ScanResult
from documents.tests.helpers import real_pdf
from regression.scenarios import matrix
from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

USERS = [*P.BOARD, "manager"]
REFUSED = [k for k in matrix.BY_KEY["documents.by_email"].who if k not in USERS]
CONTRACT = {
    "kind": "contract",
    "confidence": 95,
    "title": {"value": "Mowing 2027 (persona)", "confidence": 95},
}


@pytest.fixture
def email(world, monkeypatch):
    from core.models import FeatureSetting

    monkeypatch.setattr("documents.scanning.scan", lambda f: (ScanResult.CLEAN, "test"))
    FeatureSetting.objects.update_or_create(key="inbox", defaults={"enabled": True})
    topic, _ = InboxTopicAddress.objects.get_or_create(
        local_part="invoices", defaults={"kind": InboxTopicKind.BILLS}
    )
    email = mail(topic=topic, hold="topic")
    data = real_pdf().read()
    att = InboundAttachment(
        email=email,
        original_filename="mowing.pdf",
        content_type="application/pdf",
        size=len(data),
        sha256="0" * 64,
        scan_result=ScanResult.CLEAN,
    )
    att.file.save("attachment", ContentFile(data), save=False)
    att.save()
    inbox_documents.read_email(email, reader=lambda **sent: CONTRACT)
    return email, att


@pytest.mark.scenario("documents.by_email")
@pytest.mark.parametrize("who", USERS)
def test_an_emailed_document_opens_its_form_filled_in(world, as_, effects, email, who):
    email, att = email
    client = as_(who)
    page = client.get(reverse("inbox_email", args=[email.pk])).content.decode()
    assert "This looks like: <strong>" in page
    r = client.post(reverse("inbox_use", args=[email.pk]), {"document": str(att.pk)})
    added = AddedDocument.objects.get(created_by=world.user(who))
    assert f"added={added.pk}" in r.url
    assert "Mowing 2027 (persona)" in client.get(r.url).content.decode()
    assert not effects.emails


@pytest.mark.scenario("documents.by_email")
@pytest.mark.parametrize("who", REFUSED)
def test_nobody_else_opens_an_emailed_document(world, as_, client, effects, email, who):
    email, att = email
    effects.mark()
    asker = client if who == "anonymous" else as_(who)
    for name in ("inbox_use", "inbox_read"):
        r = asker.post(reverse(name, args=[email.pk]), {"document": str(att.pk)})
        assert r.status_code in (302, 403, 404), who
    assert not AddedDocument.objects.exists()
    assert InboundReading.objects.unscoped("test").count() == 1
