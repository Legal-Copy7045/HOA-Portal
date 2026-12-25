"""Owner feedback on sign-in: a mail outage is a friendly page, people are
shown by name, no "signed in" toast, and the code page offers the passkey as
a styled button."""

import smtplib

import pytest
from django.core.mail.backends.base import BaseEmailBackend

from community.tests.factories import LotFactory, make_member
from core import health
from core.people import display_name

pytestmark = pytest.mark.django_db


class BrokenTransport(BaseEmailBackend):
    def send_messages(self, messages):
        raise smtplib.SMTPConnectError(421, "down")


def test_login_code_with_mail_down_is_a_friendly_page(client, settings):
    """#407: the code goes after the answer, so a mail outage looks the same for an address
    with a login and one without; the page itself warns once other mail has failed too."""
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_TRANSPORT_BACKEND = "accounts.tests.test_login_polish.BrokenTransport"
    user = make_member(lots=[LotFactory()])
    answers = {
        (answer.status_code, answer["Location"])
        for answer in (
            client.post("/accounts/login/code/", {"email": email})
            for email in (user.email, "nobody@example.com")
        )
    }
    assert answers == {(302, "/accounts/login/code/confirm/")}
    email_check = {r.key: r for r in health.run_checks()}["email"]
    assert not email_check.ok


def test_people_are_names_not_numbers(client):
    user = make_member(lots=[LotFactory()])
    name = display_name(user)
    assert name and "#" not in name and str(user.pk) != name


def test_no_signed_in_toast():
    from django.template.loader import render_to_string

    assert render_to_string("account/messages/logged_in.txt", {}).strip() == ""


def test_code_page_wording():
    from pathlib import Path

    text = Path("templates/mfa/authenticate.html").read_text()
    assert "Use my passkey instead" in text and "Use a security key" not in text
    assert 'id="mfa_webauthn_authenticate"' in text  # the passkey script still finds it
