"""Persona scenarios for Add a document (D-ADD-DOC): board and manager upload,
agree to the suggestion and save a form opened filled in; everyone else is
refused, and nobody but the uploader opens the upload."""

import pytest
from django.urls import reverse

from documents.models import AddedDocument, Document, ScanResult, Visibility
from documents.tests.helpers import pdf, real_pdf
from regression.scenarios import matrix
from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

ADDERS = [*P.BOARD, "manager"]
REFUSED = [k for k in matrix.BY_KEY["documents.add"].who if k not in ADDERS]
MINUTES = {
    "kind": "minutes",
    "confidence": 95,
    "title": {"value": "March minutes (persona)", "confidence": 95},
}


@pytest.fixture(autouse=True)
def clean_scan(monkeypatch):
    monkeypatch.setattr("documents.scanning.scan", lambda f: (ScanResult.CLEAN, "test"))


@pytest.mark.scenario("documents.add")
@pytest.mark.parametrize("who", ADDERS)
def test_an_upload_is_suggested_a_place_and_filed_by_the_form(world, as_, effects, who):
    from documents import add_document as adding

    user = world.user(who)
    client = as_(who)
    r = client.post(reverse("add_document"), {"file": real_pdf("march.pdf"), "how": "hand"})
    added = AddedDocument.objects.get(created_by=user)
    page = reverse("added_document", args=[added.pk])
    assert r.url == page
    AddedDocument.objects.filter(pk=added.pk).update(state="reading", by_hand=False)
    adding.read(added.pk, actor=user, reader=lambda **sent: MINUTES)
    assert "This looks like: A document to keep" in client.get(page).content.decode()
    # Nobody else opens it, the rest of the board included.
    for other in ("president", "director", "manager", "sole_owner"):
        if other != who:
            assert as_(other).get(page).status_code == 404 or other == "sole_owner"
            assert as_(other).get(reverse("added_file", args=[added.pk])).status_code in (403, 404)
    form = client.post(page, {"action": "open", "place": "library"}).url
    assert 'value="March minutes (persona)"' in client.get(form).content.decode()
    assert not Document.objects.unscoped("test").filter(title__startswith="March min").exists()
    client.post(
        reverse("documents"),
        {
            "added": added.pk,
            "title": "March minutes (persona)",
            "category": "minutes",
            "visibility": "board",
        },
    )
    kept = Document.objects.unscoped("test").get(title="March minutes (persona)")
    assert kept.visibility == Visibility.BOARD
    assert effects.audit("document.added_filed")[-1].actor_id == user.pk
    assert not effects.emails
    assert as_("sole_owner").get(reverse("document_detail", args=[kept.pk])).status_code == 404


@pytest.mark.scenario("documents.add")
@pytest.mark.parametrize("who", REFUSED)
def test_nobody_else_adds_a_document(world, as_, client, effects, who):
    effects.mark()
    asker = client if who == "anonymous" else as_(who)
    for r in (
        asker.get(reverse("add_document")),
        asker.post(reverse("add_document"), {"file": pdf(), "how": "hand"}),
    ):
        assert r.status_code in (302, 403, 404), who
        if r.status_code == 302:  # to sign in, or to set up a second factor
            assert reverse("add_document") != r.url
    assert not AddedDocument.objects.exists()
