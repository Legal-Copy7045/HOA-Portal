"""Guided one-time set-up scripts for secrets typed on the server (Stripe and
the others), their read-only checks, and the plain-button styling fix. The
Teller script and check went with Teller (D123)."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.management import CommandError, call_command

POC = Path("infra/poc")


def test_stripe_script_checks_the_key_after_saving_it():
    script = (POC / "set-stripe-key.sh").read_text()
    assert 'read -r -s -p "Stripe restricted key (hidden): "' in script
    assert script.index("start-portal.sh") < script.index("manage.py check_stripe")


@pytest.mark.parametrize(
    "name",
    [
        "set-stripe-key.sh",
        "set-usps.sh",
        "set-bounce-mailbox.sh",
        "set-smtp2go.sh",
        "set-ses.sh",
    ],
)
def test_secret_scripts_remove_the_old_env_copy_after_a_passed_check(name):
    """D87 (R2-007), 0.43.0: the .env.before-* copy (env_backup: mode 600)
    holds the superseded secret and is shredded once the check passes; a
    failed check puts back only the script's own keys, never the whole file."""
    script = (POC / name).read_text()
    assert "cp -p .env" not in script and "set_env " not in script
    assert 'BACKUP="$(env_backup .env ' in script
    after_check = script.split("manage.py check_", 1)[1]
    assert 'env_discard_backup "$BACKUP"' in after_check
    restore = script.index('env_undo .env "$BACKUP"')
    assert restore < script.rindex('env_discard_backup "$BACKUP"')
    assert "cp .env.before" not in script


def test_stripe_script_refuses_a_full_secret_key():
    script = (POC / "set-stripe-key.sh").read_text()
    assert 'if [[ "$KEY" == sk_* ]]; then' in script
    assert "^rk_(test|live)_" in script


def test_usps_password_reaches_only_the_worker():
    compose = Path("docker-compose.yml").read_text()
    shared = compose.split("x-logging", 1)[0]
    assert "  USPS_IV_PASSWORD: " not in shared
    assert "USPS_IV_PASSWORD_SET: ${USPS_IV_PASSWORD:+true}" in shared
    worker = compose.split("\n  worker:\n", 1)[1].split("\nvolumes:", 1)[0]
    assert "USPS_IV_PASSWORD: ${USPS_IV_PASSWORD:-}" in worker
    assert "exec -T worker python manage.py check_usps_iv" in (POC / "set-usps.sh").read_text()


def test_teller_is_gone_from_the_server_scripts():
    """D123: Teller shut down; its script and check were removed."""
    assert not (POC / "set-teller.sh").exists()
    assert not Path("core/management/commands/check_teller.py").exists()


def test_check_stripe_reports_mode_and_missing_rights(monkeypatch, capsys):
    from payments import providers, stripe_api

    monkeypatch.setattr(providers, "key_for_test", lambda: "rk_test_x")
    monkeypatch.setattr(providers, "config", lambda: SimpleNamespace(held=False, problem=""))
    calls = []

    def fake_get(path, params=None, *, what="get"):
        calls.append(path)
        if path == "/v1/checkout/sessions" and len(calls) > 2:
            raise stripe_api.StripeError(403, "permission_error")
        return {"livemode": False}

    monkeypatch.setattr(stripe_api, "get", fake_get)
    call_command("check_stripe")
    assert "Stripe key OK (test mode)." in capsys.readouterr().out
    with pytest.raises(CommandError, match="lacks read rights for: checkout_sessions"):
        call_command("check_stripe")

    def refused(path, params=None, *, what="get"):
        raise stripe_api.StripeError(401, "authentication_error")

    monkeypatch.setattr(stripe_api, "get", refused)
    with pytest.raises(CommandError, match="refused the key"):
        call_command("check_stripe")


def test_check_stripe_refuses_a_full_secret_key_and_says_why(settings):
    """D87 (SEC-002): only a restricted key; the message names the fix, never the key."""
    fake = "sk_live_" + "Q" * 24  # synthetic, never a real key
    settings.PAYMENTS_PROVIDER = "stripe"
    settings.STRIPE_SECRET_KEY = fake
    settings.DEPLOYMENT_STAGE = "production"
    settings.PAYMENTS_LIVE_ALLOWED = True
    with pytest.raises(CommandError, match=r"restricted key \(rk_") as caught:
        call_command("check_stripe")
    assert fake not in str(caught.value)
    script = Path("infra/poc/set-stripe-key.sh").read_text()
    assert "sk_" in script and "restricted" in script


def test_plain_secondary_buttons_get_the_full_button_style():
    """The sign-in page's "Use my passkey instead" is type=button: it must
    get the padding and corners of every other button, not just colours."""
    css = Path("static/css/site.css").read_text()
    rule = next(
        line for line in css.splitlines() if line.startswith(".btn, :where(button[type=submit]")
    )
    assert "button.secondary" in rule and "button.danger" in rule
