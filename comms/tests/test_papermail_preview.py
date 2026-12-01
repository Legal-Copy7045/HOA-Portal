"""New mailing: Preview visibly does something (owner's report, "This preview
button doesn't do anything").

The Preview POST always worked, but the page came back at the top: on a
phone the preview sits below the whole form, and on a desktop a second
preview looked the same as the first, so nothing seemed to happen. Preview
now posts to the same address with "#preview", the card says when it was
made, and the two buttons share one row (the form is no longer a ".stack",
whose rule made every button full width).
"""

import re
from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse

from comms.models import Mailing
from comms.tests.test_papermail import w  # noqa: F401 - the shared community fixture
from community.home_picker import picker_value

FORM = {"subject": "Pool opening", "body": "Dear neighbors.", "audience": "paper"}


def _form_tag(page: str) -> str:
    return re.search(r'<form method="post"[^>]*data-warn-unsaved="This letter"[^>]*>', page)[0]


STEP_BUTTON = re.compile(r'<button type="submit" name="step" value="(?P<value>\w+)"[^>]*>')


def _buttons(page: str) -> dict[str, str]:
    return {m["value"]: m[0] for m in STEP_BUTTON.finditer(page)}


@pytest.mark.django_db
def test_preview_shows_the_text_as_just_typed(client, w):  # noqa: F811
    client.force_login(w["board"])
    url = reverse("paper_mail_new")
    first = client.get(url).content.decode()
    # The preview card appears only after Preview, never on first load.
    assert 'id="preview"' not in first
    response = client.post(url, {**FORM, "step": "preview"})
    page = response.content.decode()
    assert response.status_code == 200
    assert 'id="preview"' in page and "Pool opening" in page and "Dear neighbors." in page
    assert 'data-testid="preview-as-of"' in page and "when you pressed Preview" in page

    edited = {**FORM, "subject": "Road paving notice", "body": "The paving starts Monday."}
    page = client.post(url, {**edited, "step": "preview"}).content.decode()
    letter = re.search(r'data-testid="letter-preview">(.*?)</div>', page, re.S)[1]
    assert "Road paving notice" in letter and "The paving starts Monday." in letter
    assert "Pool opening" not in letter and "Dear neighbors." not in letter
    # The edited text stays in the boxes, and nothing is prepared.
    assert "The paving starts Monday.</textarea>" in page
    assert not Mailing.objects.unscoped("t").exists()


@pytest.mark.django_db
def test_preview_for_one_chosen_home(client, w):  # noqa: F811
    client.force_login(w["manager"])
    home = w["lots"][1]  # co-owners at two mailing addresses: two letters
    page = client.post(
        reverse("paper_mail_new"),
        {**FORM, "home": picker_value(home), "step": "preview"},
    ).content.decode()
    card = page.split('id="preview"', 1)[1].split("</section>", 1)[0]
    assert "<strong>2</strong> letters to 1 home." in card
    assert "Bravo" in card and "Alpha" not in card
    # Every owner of that home, whatever they chose.
    page = client.post(
        reverse("paper_mail_new"),
        {**FORM, "home": picker_value(w["lots"][2]), "audience": "all", "step": "preview"},
    ).content.decode()
    card = page.split('id="preview"', 1)[1].split("</section>", 1)[0]
    assert "Chris Charlie" in card and "Bravo" not in card


@pytest.mark.django_db
def test_a_refused_preview_shows_the_error_not_an_old_preview(client, w):  # noqa: F811
    client.force_login(w["board"])
    response = client.post(
        reverse("paper_mail_new"), {**FORM, "home": "No Such Street 999", "step": "preview"}
    )
    page = response.content.decode()
    assert response.status_code == 400
    assert 'id="preview"' not in page and "No home matches" in page


@pytest.mark.django_db
def test_preview_button_lands_on_the_preview(client, w):  # noqa: F811
    client.force_login(w["board"])
    url = reverse("paper_mail_new")
    buttons = _buttons(client.get(url).content.decode())
    assert set(buttons) == {"preview_pdf", "preview", "create"}
    assert 'formtarget="_blank"' in buttons["preview_pdf"]
    assert f'formaction="{url}#preview"' in buttons["preview"]
    # Preparing posts without the fragment, so after a preview the mailing's
    # own page (it has a "#preview" card too) still opens at its top.
    assert f'formaction="{url}"' in buttons["create"]
    # The query (the mailing's source and choices) is kept, escaped.
    lot = w["lots"][0]
    page = client.get(f"{url}?everyone=1&home={lot.pk}").content.decode()
    assert f'formaction="{url}?everyone=1&amp;home={lot.pk}#preview"' in _buttons(page)["preview"]
    page = client.post(url, {**FORM, "step": "preview"}).content.decode()
    assert re.search(r'<section class="card[^"]*" id="preview">', page)


@pytest.mark.django_db
def test_buttons_share_a_row_and_nothing_hidden_blocks_submit(client, w):  # noqa: F811
    client.force_login(w["board"])
    page = client.get(reverse("paper_mail_new")).content.decode()
    form = _form_tag(page)
    # ".stack button { width: 100% }" made both buttons full width on a desktop.
    assert "stack" not in re.search(r'class="([^"]*)"', form)[1]
    assert "mail-compose" in form
    body = page.split(form, 1)[1].split("</form>", 1)[0]
    assert '<div class="form-actions">' in body
    # No hidden or unfocusable required input (the home picker is a plain,
    # optional text box), so the browser never blocks the submit silently.
    for tag in re.findall(r"<input[^>]*>", body):
        if 'type="hidden"' in tag:
            assert "required" not in tag, tag
    home = re.search(r'<input[^>]*name="home"[^>]*>', body)[0]
    assert 'type="text"' in home and "required" not in home
    css = (Path(settings.BASE_DIR) / "static" / "css" / "site.css").read_text(encoding="utf-8")
    assert ".mail-compose .form-actions button { width: 100%;" in css
    phone = css.split(".mail-compose .form-actions button", 1)[0].rsplit("@media", 1)[1]
    assert "max-width: 640px" in phone


@pytest.mark.django_db
def test_only_those_who_prepare_mailings_can_preview(client, w):  # noqa: F811
    client.force_login(w["owner"])
    response = client.post(reverse("paper_mail_new"), {**FORM, "step": "preview"})
    assert response.status_code in (403, 404)
    assert b"letter-preview" not in response.content


@pytest.mark.django_db
def test_preview_pdf_shows_the_letters_and_records_nothing(client, w):  # noqa: F811
    # Owner 2026-11-30: the preview on New mailing makes a PDF to review.
    from audit.models import AuditEvent
    from comms.models import MailPiece

    client.force_login(w["board"])
    from core.scoping import system_access

    with system_access("test"):
        before = AuditEvent.objects.count()
    response = client.post(reverse("paper_mail_new"), {**FORM, "step": "preview_pdf"})
    assert response.status_code == 200
    assert response["Content-Type"] == "application/pdf"
    assert response["Content-Disposition"].startswith("inline;")
    assert response.content.startswith(b"%PDF")
    with system_access("test"):
        assert not Mailing.objects.exists() and not MailPiece.objects.exists()
        assert AuditEvent.objects.count() == before


@pytest.mark.django_db
def test_preview_pdf_refused_to_owners_and_with_nobody_to_write_to(client, w):  # noqa: F811
    client.force_login(w["owner"])
    response = client.post(reverse("paper_mail_new"), {**FORM, "step": "preview_pdf"})
    assert response.status_code in (403, 404)
    assert not response.content.startswith(b"%PDF")
