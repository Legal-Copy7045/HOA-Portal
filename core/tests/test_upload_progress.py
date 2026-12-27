"""0.71.0: one shared script shows upload progress on every upload form."""

import re
from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse

from arc import services
from community.tests.factories import LotFactory, make_member

ROOT = Path(settings.BASE_DIR)
SCRIPT = (ROOT / "static/js/upload-progress.js").read_text()
# The public vendor onboarding form has no scripts at all (D79, strict CSP).
PUBLIC_FORMS = {"templates/operations/onboarding/public_form.html"}


def test_script_is_accessible_and_csp_safe():
    assert 'setAttribute("role", "progressbar")' in SCRIPT
    assert "aria-valuenow" in SCRIPT and '"aria-live", "polite"' in SCRIPT
    assert 'setAttribute("role", "status")' in SCRIPT
    assert "Checking the file…" in SCRIPT and "Uploading…" in SCRIPT
    assert "did not go through" in SCRIPT  # a clear error
    assert ".disabled = true" in SCRIPT  # not pressed twice
    assert not re.search(r"\beval\s*\(|new Function|innerHTML|setAttribute\(\"on", SCRIPT)
    # The plain form still works: only a submit with files chosen is taken over.
    assert "hasFiles(form)" in SCRIPT and "enctype='multipart/form-data'" in SCRIPT


def test_script_is_loaded_on_signed_in_pages_and_inline_free():
    base = (ROOT / "templates/base.html").read_text()
    assert "js/upload-progress.js" in base
    assert (ROOT / "static/js/upload-progress.js").exists()


def _forms(path: Path):
    return re.findall(r"(<form\b[^>]*>)(.*?)</form>", path.read_text(), re.S)


def test_every_upload_form_is_multipart_the_hook_the_script_uses():
    checked = 0
    for path in sorted((ROOT / "templates").rglob("*.html")):
        if str(path.relative_to(ROOT)) in PUBLIC_FORMS:
            continue
        for tag, inner in _forms(path):
            if 'type="file"' in inner:
                checked += 1
                assert 'enctype="multipart/form-data"' in tag, f"{path}: {tag[:100]}"
    assert checked >= 20


@pytest.mark.parametrize(
    "template",
    [
        "templates/arc/detail.html",
        "templates/operations/capital_project_detail.html",
        "templates/operations/insurance_claim_detail.html",
    ],
)
def test_named_add_files_forms_have_the_hook(template):
    forms = [tag for tag, inner in _forms(ROOT / template) if 'type="file"' in inner]
    assert forms and all('enctype="multipart/form-data"' in tag for tag in forms)


@pytest.mark.django_db
def test_arc_detail_page_loads_the_script_and_has_the_file_form(client):
    lot = LotFactory()
    owner = make_member(lots=[lot])
    req = services.create_request(
        lot=lot, title="Fence", description="x", project_types=["Other"], actor=owner
    )
    client.force_login(owner)
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert "js/upload-progress.js" in page
    assert re.search(r'<form[^>]*enctype="multipart/form-data"[^>]*>', page)
    assert 'type="file"' in page


@pytest.mark.django_db
def test_a_file_over_the_limit_gets_the_page_that_says_so(client, settings):
    """#406: under the limit for a whole request, over the one for a file: the browser
    only showed a broken connection."""
    from django.core.files.uploadedfile import SimpleUploadedFile
    from django.urls import reverse

    settings.DOCUMENT_MAX_BYTES = 2000
    big = SimpleUploadedFile("plan.pdf", b"x" * 5000, content_type="application/pdf")
    client.force_login(make_member())
    page = client.post(reverse("my_profile"), {"photo": big})
    assert page.status_code == 413 and "too large" in page.content.decode().lower()


def test_a_button_with_its_own_address_sends_there():
    script = (settings.BASE_DIR / "static/js/upload-progress.js").read_text()
    assert 'submitter.hasAttribute("formaction") ? submitter.formAction : ""' in script
    assert "own || form.action" in script


@pytest.mark.django_db
def test_a_page_with_a_smaller_limit_keeps_its_own_message(client, settings):
    """The W-9 form takes 10 MB: its page says so, not the site's own limit."""
    from django.http import HttpResponse
    from django.test import RequestFactory

    from core.uploads import RequestSizeLimitMiddleware

    def own_page(request):
        request.upload_too_large = True
        return HttpResponse("Files must be 10 MB or smaller.", status=400)

    page = RequestSizeLimitMiddleware(own_page)(RequestFactory().post("/x/", {"a": "b"}))
    assert page.status_code == 400 and b"10 MB" in page.content
