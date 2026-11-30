"""The association's logo in every HTML email (0.48.0, D126, D117): inline
by Content-ID through core.email (any SMTP backend) and as an SMTP2Go
``inline`` through the HTTP API; a logo too big to attach, or one the API
cannot carry, is shown from the portal's own absolute address."""

from __future__ import annotations

import pytest
from django.core import mail
from django.core.mail import send_mail

from comms import smtp2go
from comms.tests.test_smtp2go import KEY, OWNER_EMAIL, FakeSmtp2go
from community import branding
from core import email_html

pytestmark = pytest.mark.django_db


@pytest.fixture
def relay(settings):
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_PROVIDER = "smtp"
    settings.EMAIL_REDIRECT_ALL_TO = ""
    mail.outbox = []


@pytest.fixture
def fake(settings, monkeypatch):
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_PROVIDER = "smtp2go"
    settings.SMTP2GO_API_KEY = KEY
    settings.SMTP2GO_REGION = "global"
    settings.EMAIL_REDIRECT_ALL_TO = ""
    fake = FakeSmtp2go()
    monkeypatch.setattr(smtp2go, "transport", fake)
    mail.outbox = []
    return fake


def _html(message) -> str:
    return next(c for c, mime in message.alternatives if mime == "text/html")


def test_smtp_backends_get_the_logo_inline(relay):
    assert branding.email_logo() is not None  # the default leaf has a PNG
    send_mail("Hello", "Body text", None, [OWNER_EMAIL])
    sent = mail.outbox[0]
    assert 'src="cid:site-logo"' in _html(sent)
    raw = sent.message().as_string()
    assert "Content-ID: <site-logo>" in raw and "image/png" in raw
    assert sent.message().get_content_type() == "multipart/related"
    assert sent.body == "Body text"  # the plain text is unchanged


def test_a_big_logo_is_linked_from_the_portal(relay, monkeypatch):
    monkeypatch.setattr(email_html, "INLINE_LOGO_MAX", 10)
    send_mail("Hello", "Body text", None, [OWNER_EMAIL])
    sent = mail.outbox[0]
    html = _html(sent)
    assert f'src="{branding.email_logo()["url"]}"'.replace("&", "&amp;") in html
    assert not sent.attachments


def test_no_png_logo_means_the_name_alone(relay, monkeypatch):
    monkeypatch.setattr(branding, "email_logo", lambda: None)
    send_mail("Hello", "Body text", None, [OWNER_EMAIL])
    assert "<img" not in _html(mail.outbox[0])


def test_smtp2go_sends_the_logo_as_an_inline(fake):
    send_mail("Hello", "Body text", "portal@example.org", [OWNER_EMAIL])
    body = fake.sent()[0]["body"]
    assert 'src="cid:site-logo"' in body["html_body"]
    (inline,) = body["inlines"]
    assert inline["filename"] == "site-logo" and inline["mimetype"] == "image/png"
    assert "attachments" not in body  # the logo is not an attachment


def test_smtp2go_falls_back_to_the_absolute_address(fake, monkeypatch):
    def too_big(message, *, inline=False):
        if inline:
            raise smtp2go.Smtp2goError("too_large")
        return []

    monkeypatch.setattr(smtp2go, "_attachments", too_big)
    send_mail("Hello", "Body text", "portal@example.org", [OWNER_EMAIL])
    body = fake.sent()[0]["body"]
    assert "inlines" not in body and "cid:" not in body["html_body"]
    assert branding.email_logo()["url"].replace("&", "&amp;") in body["html_body"]


def test_the_email_logo_sits_on_the_band_without_a_white_tile():
    # Owner, 0.52.0: phones showed a white frame round the logo that desktop
    # mail did not; the logo sits straight on the band, as in the portal.
    from pathlib import Path

    html = (Path(__file__).resolve().parents[2] / "templates" / "email" / "base.html").read_text()
    img = html[html.index("<img") : html.index(">", html.index("<img"))]
    assert "background" not in img and "padding" not in img and "border-radius" not in img
