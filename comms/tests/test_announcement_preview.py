"""Preview the letter before submitting an announcement (owner 2026-12-22:
"Publishing an announcement, when using the 'also send as mail' option,
should give the option to preview the annoucement PDF, before submitting").

The preview is the paper letters the mailing would print, for the same homes
and with the same words; making it publishes, drafts, sends and records
nothing.
"""

from __future__ import annotations

import io
import re
from pathlib import Path
from unittest import mock

import pytest
from django.conf import settings as dj_settings
from django.core import mail
from django.urls import reverse

from audit.models import AuditEvent
from comms import owner_comms, papermail
from comms.models import Announcement, Mailing, MailPiece, OwnerCommunication
from comms.tests.test_papermail import w  # noqa: F401 - the shared community fixture
from comms.tests.test_prelaunch_send import production  # noqa: F401
from community import services as community
from community.tests.factories import make_member
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

FORM = {
    "title": "Pool opening",
    "body": "The pool opens on May 30.\n\nBring your pool tag.",
    "audience": "members",
    "also_mail": "on",
}
PREVIEW = {**FORM, "step": "preview_pdf"}


@pytest.fixture(autouse=True)
def _no_worker():
    with mock.patch("core.background._defer"), mock.patch("community.tasks.notify_board.defer"):
        yield


def _pages(data: bytes) -> list[str]:
    from pypdf import PdfReader

    return [" ".join(p.extract_text().split()) for p in PdfReader(io.BytesIO(data)).pages]


def _post(client, data):
    return client.post(reverse("announcements"), data)


def _nothing_made():
    with system_access("t"):
        assert not Announcement.objects.exists()
        assert not OwnerCommunication.objects.exists()
        assert not Mailing.objects.exists() and not MailPiece.objects.exists()
    assert not mail.outbox


@pytest.mark.parametrize("who", ["board", "manager"])
def test_the_preview_shows_every_letter_and_makes_nothing(client, w, who):  # noqa: F811
    client.force_login(w[who])
    with system_access("t"):
        before = AuditEvent.objects.count()
    response = _post(client, PREVIEW)
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    assert response["Content-Disposition"].startswith("inline;")
    assert response["Cache-Control"] == "private, no-store"
    pages = _pages(response.content)
    assert len(pages) == 4  # one letter per paper home and address
    for page in pages:
        assert "Pool opening" in page and "Bring your pool tag." in page
    assert not any("Chris Charlie" in page for page in pages)  # gets the email
    _nothing_made()
    with system_access("t"):
        assert AuditEvent.objects.count() == before


def test_the_preview_is_the_letter_that_is_mailed(client, w):  # noqa: F811
    client.force_login(w["manager"])
    previewed = _pages(_post(client, PREVIEW).content)
    _post(client, FORM)
    with system_access("t"):
        comm = OwnerCommunication.objects.get(kind="announcement")
    st = owner_comms.approve(comm, actor=w["board"])
    with system_access("t"):
        mailing = Mailing.objects.get(pk=st.release.mailing_id)
        data, _count = papermail.letters_pdf(mailing, duplex=False)
    assert previewed == _pages(data)


def test_the_preview_leaves_out_homes_the_one_owner_rule_covers(client, w):  # noqa: F811
    from community.models import ContactProfile, Person

    with system_access("t"):
        lee = Person.objects.get(display_name="Lee Bravo")
        ContactProfile.objects.update_or_create(
            person=lee, defaults={"electronic_notice_consent": True}
        )
        Person.objects.filter(pk=lee.pk).update(email="lee@example.org")
    client.force_login(w["board"])
    assert any("Kim Bravo" in p for p in _pages(_post(client, PREVIEW).content))
    community.set_rule(
        key=owner_comms.ONE_OWNER_RULE, value="true", citation="Bylaws 3.2", actor=SYSTEM
    )
    pages = _pages(_post(client, PREVIEW).content)
    assert pages and not any("Bravo" in p for p in pages)


def test_a_pre_launch_preview_has_only_the_owners_left_on_paper(client, production, w):  # noqa: F811
    from community.models import Person

    with system_access("t"):
        Person.objects.filter(display_name="Delta Family Trust").update(email="t@example.org")
        Person.objects.filter(display_name__in=["Kim Bravo", "Pat Alpha"]).update(email="")
    client.force_login(w["board"])
    data = {k: v for k, v in PREVIEW.items() if k != "also_mail"} | {"prelaunch": "on"}
    pages = _pages(_post(client, data).content)
    assert any("Kim Bravo" in p for p in pages)
    assert not any("Delta Family Trust" in p for p in pages)
    _nothing_made()


def test_the_volunteer_sentence_is_in_the_preview(client, w):  # noqa: F811
    from types import SimpleNamespace

    client.force_login(w["board"])
    activity = SimpleNamespace(pk=7, title="Lawn care")
    with mock.patch("comms.views._volunteer_activities", return_value=[activity]):
        response = _post(client, {**PREVIEW, "volunteer_activity": "7"})
    assert "To volunteer, sign in to the portal" in _pages(response.content)[0]


@pytest.mark.parametrize(
    ("change", "words"),
    [
        ({"also_mail": ""}, "Check the box to mail this announcement"),
        ({"audience": "board"}, "Only an announcement to members is mailed."),
        ({"body": ""}, "This field is required."),
        ({"expires_at": "2020-01-01"}, "The expiry must be after it is published."),
        ({"body": "x" * (papermail.MAX_BODY + 1)}, "The letter is too long"),
    ],
)
def test_a_preview_that_cannot_be_made_says_why_and_keeps_the_text(client, w, change, words):  # noqa: F811
    client.force_login(w["board"])
    response = _post(client, {**PREVIEW, **change})
    page = response.content.decode()
    assert response["Content-Type"].startswith("text/html")
    assert words in page and 'value="Pool opening"' in page
    _nothing_made()


def test_the_notice_page_says_why_its_letter_cannot_be_made(client, w):  # noqa: F811
    client.force_login(w["board"])
    _post(client, FORM)
    with system_access("t"):
        comm = OwnerCommunication.objects.get(kind="announcement")
    url = reverse("owner_communication_letter", args=[comm.pk])
    assert client.get(url)["Content-Type"] == "application/pdf"
    for name in ("_mailing_defaults", "preview_letters"):
        with mock.patch.object(
            owner_comms, name, side_effect=papermail.PaperMailError("No notice to print.")
        ):
            response = client.get(url, follow=True)
        assert response.status_code == 200 and b"No notice to print." in response.content


def test_owners_cannot_preview(client, w):  # noqa: F811
    for user in (w["owner"], make_member()):
        client.force_login(user)
        response = _post(client, PREVIEW)
        assert response.status_code in (403, 404)
        assert not response.content.startswith(b"%PDF")
    client.force_login(w["owner"])
    assert b"announcement-preview-pdf" not in client.get(reverse("announcements")).content


def test_the_button_opens_a_new_tab_and_publish_stays_the_default(client, w):  # noqa: F811
    client.force_login(w["board"])
    page = client.get(reverse("announcements")).content.decode()
    form = page.split('class="announce-form"', 1)[1].split("</form>", 1)[0]
    buttons = re.findall(r'<button type="submit"[^>]*>', form)
    # Enter in a field presses the first button: Publish, as before.
    assert len(buttons) == 3 and "step" not in buttons[0]
    assert 'value="save_draft"' in buttons[1]
    assert 'value="preview_pdf"' in buttons[2] and 'formtarget="_blank"' in buttons[2]
    # Shown only while a box that mails it is checked.
    css = (Path(dj_settings.BASE_DIR) / "static" / "css" / "site.css").read_text(encoding="utf-8")
    assert '.announce-form:not(:has(:is([name="also_mail"], [name="prelaunch"]):checked))' in css
