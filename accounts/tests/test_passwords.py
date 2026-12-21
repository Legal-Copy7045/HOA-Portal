import hashlib
import io
import urllib.error
from unittest import mock

import pytest
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError

from accounts.validators import BreachedPasswordValidator, breach_count

BREACHED = "password123456"


def _range_response(password: str, count: int = 42):
    digest = hashlib.sha1(password.encode(), usedforsecurity=False).hexdigest().upper()
    body = f"0000000000000000000000000000000000A:1\r\n{digest[5:]}:{count}\r\n"
    return mock.MagicMock(__enter__=lambda s: io.BytesIO(body.encode()), __exit__=lambda *a: None)


def test_breached_password_is_rejected(settings):
    settings.PASSWORD_BREACH_CHECK = True
    with (
        mock.patch("urllib.request.urlopen", return_value=_range_response(BREACHED)) as call,
        pytest.raises(ValidationError, match="data breach"),
    ):
        BreachedPasswordValidator().validate(BREACHED)
    sent_url = call.call_args.args[0].full_url
    assert sent_url.endswith(
        hashlib.sha1(BREACHED.encode(), usedforsecurity=False).hexdigest().upper()[:5]
    )
    assert BREACHED not in sent_url


def test_unbreached_password_passes(settings):
    settings.PASSWORD_BREACH_CHECK = True
    with mock.patch("urllib.request.urlopen", return_value=_range_response("something else")):
        BreachedPasswordValidator().validate("a perfectly fresh passphrase")


def test_api_outage_fails_open_with_a_warning(settings, caplog):
    settings.PASSWORD_BREACH_CHECK = True
    with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")):
        assert breach_count("anything at all") is None
        BreachedPasswordValidator().validate("anything at all")
    assert "password.breach_check_unavailable" in caplog.text


@pytest.mark.parametrize("password", ["short", "elevenchars"])
def test_minimum_length_is_twelve(password):
    with pytest.raises(ValidationError):
        validate_password(password)


@pytest.mark.parametrize(
    ("password", "missing"),
    [
        ("rivers and orchards in autumn", "a capital letter, a number and a symbol"),
        ("Rivers and orchards 2026", "a symbol"),
        ("RIVERS & ORCHARDS 2026", "a lower-case letter"),
    ],
    ids=["words-only", "no-symbol", "no-lower-case"],
)
def test_a_new_password_must_be_complex(password, missing):
    with pytest.raises(ValidationError, match=missing) as raised:
        validate_password(password)
    assert "password_not_complex" in [e.code for e in raised.value.error_list]


def test_a_complex_password_passes():
    validate_password("Rivers & orchards 2026")


def test_the_complexity_rule_is_stated_as_help():
    from django.contrib.auth.password_validation import password_validators_help_texts

    assert "capital and lower-case letters, a number and a symbol" in " ".join(
        password_validators_help_texts()
    )
