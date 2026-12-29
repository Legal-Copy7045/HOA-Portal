"""D117 (item 3): every outgoing email is multipart/alternative with a branded
HTML part next to its plain text; links stay absolute and safe; no remote
images."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from django.conf import settings
from django.core import mail
from django.core.mail import EmailMessage, send_mail

from core import email as portal_email
from core import email_html
from core.email import RedirectingBackend

pytestmark = pytest.mark.django_db
ROOT = Path(settings.BASE_DIR)


@pytest.fixture
def relay(settings):
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_REDIRECT_ALL_TO = ""
    mail.outbox = []


def _parts(message):
    html = [c for c, mime in message.alternatives if mime == "text/html"]
    return message.body, html


@pytest.mark.parametrize("kind", ["notice", "statement", "digest", "board", "account", "other"])
def test_every_kind_gets_html_and_keeps_its_plain_text(relay, kind):
    from community.tests.factories import make_member

    to = make_member().email  # someone without a login is never pointed to My profile (#690)
    with portal_email.mail_kind(kind):
        send_mail("Subject", "Hello owner.\n\nSecond paragraph.", None, [to])
    sent = mail.outbox[0]
    text, html = _parts(sent)
    assert text.startswith("Hello owner.")  # the plain part is untouched
    assert len(html) == 1
    assert "<html" in html[0] and "Hello owner." in html[0]
    assert email_html.association_name() in html[0]
    assert "My profile" in html[0]  # why they got it and how to change notices
    # The plain text and HTML side by side; with the inline logo (0.48.0) the
    # pair sits in a multipart/related next to the picture.
    msg = sent.message()
    assert msg.get_content_type() in ("multipart/alternative", "multipart/related")
    assert any(p.get_content_type() == "multipart/alternative" for p in msg.walk())


def test_the_branding_and_footer_come_from_the_base_template():
    html = email_html.render_html("A subject", "Body line.", "notice")
    assert email_html.BRAND in html and "max-width:600px" in html
    assert "official notice" in html and "initial-scale=1" in html
    assert settings.PORTAL_BASE_URL + "/account/profile/" in html


def test_links_are_absolute_escaped_and_buttons(relay):
    url = settings.PORTAL_BASE_URL + "/vendor-form/start/abc123/"
    body = f"Open it here:\n{url}\n\nAlso see {url}x. <script>alert(1)</script>\n- one\n- two <b>"
    html = email_html.render_html("S", body)
    assert f'href="{url}"' in html and "Open the link" in html
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "<li" in html and "two &lt;b&gt;" in html


def test_javascript_and_other_schemes_never_become_links():
    html = email_html.render_html("S", "javascript:alert(1) and ftp://x.test/a data:text/html,hi")
    assert 'href="javascript' not in html and 'href="ftp' not in html and 'href="data' not in html


def test_no_remote_images_or_scripts_in_any_email():
    html = email_html.render_html("S", "Hi https://example.org/a.png")
    assert "<img" not in html and "<script" not in html and "src=" not in html
    assert "url(" not in html


def test_the_signature_is_not_repeated_and_html_messages_are_left_alone(relay):
    send_mail("S", "Body\n\n-- \nOak Creek Farms HOA", None, ["a@example.com"])
    _text, html = _parts(mail.outbox[0])
    assert "Body" in html[0] and "-- " not in html[0]
    mail.outbox = []
    message = EmailMessage("S", "<p>x</p>", None, ["a@example.com"])
    message.content_subtype = "html"
    RedirectingBackend().send_messages([message])
    assert not getattr(mail.outbox[0], "alternatives", [])


def test_the_original_message_is_not_changed(relay):
    message = EmailMessage("S", "Body", None, ["a@example.com"])
    message.attach("a.txt", "attached", "text/plain")
    RedirectingBackend().send_messages([message])
    assert not hasattr(message, "alternatives")  # the caller's message is untouched
    sent = mail.outbox[0]
    assert sent.attachments and sent.alternatives[0][1] == "text/html"  # a plain EmailMessage too


def test_the_vendor_onboarding_invitation_is_branded(relay, settings):
    from community.models import Role
    from community.tests.factories import make_member
    from operations import vendor_onboarding as vo
    from operations.tests.vendor_helpers import enable, send_open_link

    enable(settings)
    manager = make_member(roles=[Role.MANAGER])
    vendor = vo.invite_vendor(
        name="Pond Pros (demo)",
        email="vendor@example.test",
        services="",
        vendor_type="contractor",
        actor=manager,
    )
    send_open_link(vendor.onboarding_rounds.get())
    text, html = _parts(mail.outbox[-1])
    assert "/vendor-form/start/" in text
    assert "/vendor-form/start/" in html[0] and "Open the link" in html[0]


def test_the_account_invitation_renders_to_html():
    import datetime

    from accounts import invite_email

    parts = invite_email.compose(
        person=None,
        link="https://portal.example/x/",
        expires_at=datetime.datetime(2026, 12, 22, tzinfo=datetime.UTC),
        sample="no_home",
    )
    html = email_html.render_html(
        parts["subject"],
        parts["text"],
        "account",
        buttons={"https://portal.example/x/": parts["button"]},
    )
    assert "https://portal.example/x/" in html and "Welcome to" in html
    assert ">Activate your account</a>" in html


def test_every_email_goes_through_the_one_backend():
    """Nothing sends mail around core.email.RedirectingBackend: the only
    modules that speak SMTP or build connections are the transport itself and
    the credential checker (a login test that sends no message)."""
    allowed = {"core/email.py", "core/credential_checks.py", "comms/smtp2go.py"}
    offenders = []
    for path in ROOT.rglob("*.py"):
        rel = str(path.relative_to(ROOT))
        parts = set(path.relative_to(ROOT).parts)
        if parts & {"tests", ".venv", ".claude", "migrations", "regression"} or rel in allowed:
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import) and any(a.name == "smtplib" for a in node.names):
                offenders.append(rel)
            if (
                isinstance(node, ast.Attribute)
                and node.attr in {"sendmail", "send_message"}
                and re.search(r"smtp", ast.dump(node.value), re.IGNORECASE)
            ):
                offenders.append(rel)
    assert offenders == []
