"""0.51.0 owner reports: the Django secret key row and the test email's reason."""

from __future__ import annotations

import smtplib

import pytest

from comms import smtp2go
from core import keys_views
from core.email import send_failure_words


def test_the_django_secret_key_row_reads_django_s_own_setting(settings):
    settings.SECRET_KEY = "test-only-" + "x" * 50
    rows = {row["name"]: row for row in keys_views._server_only_rows()}
    assert rows["DJANGO_SECRET_KEY"]["set"] is True


@pytest.mark.parametrize(
    ("exc", "words"),
    [
        (smtp2go.Smtp2goError("auth", 401), "SMTP2Go: SMTP2Go refused the API key"),
        (smtplib.SMTPAuthenticationError(535, b"no"), "refused the user name or password"),
        (smtplib.SMTPSenderRefused(550, b"no", "a@example.test"), "refused the sender address"),
        (ConnectionRefusedError(), "could not be reached"),
    ],
    ids=["smtp2go", "smtp-auth", "smtp-sender", "network"],
)
def test_a_failed_test_email_says_why(exc, words):
    assert words in send_failure_words(exc)


def test_the_reason_never_carries_an_address():
    exc = smtplib.SMTPSenderRefused(550, b"no", "someone@example.test")
    assert "example.test" not in send_failure_words(exc)
