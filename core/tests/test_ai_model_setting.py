"""The AI model on its own (0.52.0, owner): a non-secret setting on Keys and
connections next to the Gemini key. Sysadmins only, with a fresh second
factor; a short model id only; tested with the saved key before it is saved
(a model Gemini doesn't know is refused, no "save anyway"); audited with the
old and new model ids; the board told; the same board rule as the Gemini key
(D111); core/ai.py uses the saved model, else the default."""

from __future__ import annotations

import io
import json
import time
import urllib.error

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import make_member
from core import ai, credential_checks, credentials, fresh_mfa, security_level
from core.credential_checks import TestResult as Result

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path (the rows pinned below); the
    owner's starting values (D181 addendum) are tested in
    core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "keys.service_change")


GEMINI = "TESTONLY-gemini-key-000000000000"  # nosec B105 - fictional
CHECK = {"check": "keys-confirmed"}
PASSED = Result(True, "ok", "Fake provider accepted it.")


@pytest.fixture
def admin():
    return make_member(roles=[Role.SYSADMIN])


def _mfa(client, user):
    client.force_login(user)
    session = client.session
    session[fresh_mfa.SESSION_KEY] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


class FakeModels:
    """Answers Gemini's model lookup: known models 200, others 404."""

    def __init__(self, known=("gemini-flash-lite-latest", "gemini-2.5-pro")):
        self.known = set(known)
        self.urls: list[str] = []
        self.keys: list[str] = []

    def __call__(self, req, timeout=None):
        url = req.full_url
        self.urls.append(url)
        self.keys.append(req.get_header("X-goog-api-key"))
        name = url.rsplit("/models/", 1)[1].split(":", 1)[0]
        if name not in self.known:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b"{}"))
        return io.BytesIO(json.dumps({"name": f"models/{name}"}).encode())


@pytest.fixture
def gemini(monkeypatch, settings):
    settings.GEMINI_MODEL = "gemini-flash-lite-latest"
    fake = FakeModels()
    monkeypatch.setattr("core.ai.urllib.request.urlopen", fake)
    return fake


@pytest.fixture
def key_saved(admin):
    credentials.save(admin, "ai", {"GEMINI_API_KEY": GEMINI})
    credentials.forget()


def _post(client, data):
    return client.post(reverse("keys_service", args=["ai_model"]), {**CHECK, **data})


# --- the setting ---------------------------------------------------------------------------


def test_the_model_is_its_own_service_next_to_the_key():
    names = [s.key for s in credentials.SERVICES]
    assert names.index("ai_model") == names.index("ai") + 1
    assert credentials.BY_KEY["ai"].names == ("GEMINI_API_KEY",)
    svc = credentials.BY_KEY["ai_model"]
    assert svc.names == ("GEMINI_MODEL",)
    assert not svc.field("GEMINI_MODEL").secret and svc.must_pass and svc.audit_values
    # The same board rule as the Gemini key (D111).
    assert svc.approval == credentials.BY_KEY["ai"].approval is True


def test_keys_and_connections_shows_it_with_the_model_in_use(client, admin, gemini):
    _mfa(client, admin)
    page = client.get(reverse("keys_connections")).content.decode()
    assert 'id="keys-ai_model"' in page  # status only on the overview (owner 2026-12-02)
    assert page.index('id="keys-ai"') < page.index('id="keys-ai_model"')
    page = client.get(reverse("keys_service", args=["ai_model"])).content.decode()
    assert 'data-testid="ai-model-in-use"' in page and "(the default)" in page
    assert 'type="password"' not in page
    assert 'data-testid="ai-model-default"' not in page  # nothing saved: already the default


# --- authorization ----------------------------------------------------------------------


@pytest.mark.parametrize("who", ["board", "manager", "owner"])
def test_only_a_sysadmin_changes_the_model(client, who, gemini):
    kwargs = {"board": {"board": True}, "manager": {"roles": [Role.MANAGER]}, "owner": {}}[who]
    user = make_member(**kwargs)
    _mfa(client, user)
    url = reverse("keys_service", args=["ai_model"])
    assert client.get(url).status_code == 403
    response = _post(client, {"action": "save", "GEMINI_MODEL": "gemini-2.5-pro", "confirm": "on"})
    assert response.status_code == 403
    with pytest.raises(PermissionDenied):
        credentials.save(user, "ai_model", {"GEMINI_MODEL": "gemini-2.5-pro"}, test=PASSED)
    assert credentials.get("GEMINI_MODEL") == "gemini-flash-lite-latest"


def test_without_a_fresh_second_factor_nothing_is_saved(client, admin, key_saved, gemini):
    client.force_login(admin)
    response = _post(client, {"action": "save", "GEMINI_MODEL": "gemini-2.5-pro", "confirm": "on"})
    assert response.status_code == 302  # to the passkey / authenticator check
    assert not credentials.portal_names("ai_model")
    assert credentials.get("GEMINI_MODEL") == "gemini-flash-lite-latest"


# --- validation ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "..",
        ".",
        "gemini/../../files",
        "gemini?key=x",
        "gemini flash",
        "gemini%2F..",
        "gemini:generateContent",
        "-gemini",
        "a" * 65,
        "gemini\nx",
        "gémini",
    ],
)
def test_only_a_short_model_id_is_accepted(value):
    assert not ai.valid_model(value)
    result = credential_checks.run("ai_model", {"GEMINI_MODEL": value})
    assert not result.ok and result.code == "format"


@pytest.mark.parametrize("value", ["gemini-flash-lite-latest", "gemini-2.5-pro", "Model_1.5-x"])
def test_model_ids_are_accepted(value):
    assert ai.valid_model(value)
    values = {"GEMINI_MODEL": value}
    assert credential_checks.validate("ai_model", values, merged=values) == []


def test_a_bad_id_is_refused_on_the_page(client, admin, key_saved, gemini):
    _mfa(client, admin)
    page = _post(client, {"action": "save", "GEMINI_MODEL": "../x", "confirm": "on"})
    assert page.status_code == 200
    assert "Nothing was saved" in page.content.decode() or "Test failed" in page.content.decode()
    assert credentials.get("GEMINI_MODEL") == "gemini-flash-lite-latest"
    assert gemini.urls == []  # never sent anywhere


# --- tested with the saved key before saving -----------------------------------------------


def test_saving_tests_the_new_model_with_the_saved_key(client, admin, key_saved, gemini):
    _mfa(client, admin)
    response = _post(client, {"action": "save", "GEMINI_MODEL": "gemini-2.5-pro", "confirm": "on"})
    assert response.status_code == 302
    assert gemini.urls[-1].endswith("/models/gemini-2.5-pro") and gemini.keys[-1] == GEMINI
    credentials.forget()
    # Only one board member (the admin's own board check): no one else to approve, so at once.
    assert credentials.get("GEMINI_MODEL") == "gemini-2.5-pro"
    assert credentials.get("GEMINI_API_KEY") == GEMINI  # the key was not typed and is kept
    assert ai.current_model() == "gemini-2.5-pro"


def test_a_model_gemini_does_not_know_is_refused_plainly(client, admin, key_saved, gemini):
    _mfa(client, admin)
    page = _post(
        client,
        {"action": "save", "GEMINI_MODEL": "gemini-0.1-retired", "confirm": "on"},
    ).content.decode()
    assert "Gemini has no model called" in page and "gemini-0.1-retired" in page
    assert "HTTP" not in page.split("Gemini has no model called", 1)[1][:200]
    assert "save_anyway" not in page  # the test must pass: no "save anyway"
    credentials.forget()
    assert credentials.get("GEMINI_MODEL") == "gemini-flash-lite-latest"
    with pytest.raises(credentials.CredentialError):
        credentials.save(
            admin,
            "ai_model",
            {"GEMINI_MODEL": "gemini-0.1-retired"},
            test=credential_checks.run("ai_model", {"GEMINI_MODEL": "gemini-0.1-retired"}),
            saved_anyway=True,
        )
    refused = credential_checks.run("ai_model", {"GEMINI_MODEL": "gemini-0.1-retired"})
    assert refused.code == "model_not_found"


def test_without_a_saved_key_the_model_cannot_be_tested_or_saved(admin, gemini, settings):
    settings.GEMINI_API_KEY = ""
    result = credential_checks.run("ai_model", {"GEMINI_MODEL": "gemini-2.5-pro"})
    assert not result.ok and result.code == "no_key"
    with pytest.raises(credentials.CredentialError):
        credentials.save(admin, "ai_model", {"GEMINI_MODEL": "gemini-2.5-pro"}, test=result)
    with pytest.raises(credentials.CredentialError):
        credentials.save(admin, "ai_model", {"GEMINI_MODEL": "gemini-2.5-pro"})  # untested


# --- audit, board notice, the default ----------------------------------------------------------


def test_the_change_is_audited_with_old_and_new_model_and_the_board_told(
    client, admin, key_saved, gemini, django_capture_on_commit_callbacks
):
    make_member(board=True)  # someone to tell (and, by the level, to refuse or approve it)
    mail.outbox.clear()
    _mfa(client, admin)
    with django_capture_on_commit_callbacks(execute=True):
        _post(client, {"action": "save", "GEMINI_MODEL": "gemini-2.5-pro", "confirm": "on"})
    row = AuditEvent.objects.filter(
        action="system.credential_saved", metadata__service="ai_model"
    ).get()
    assert row.metadata["names"] == "GEMINI_MODEL"
    assert row.metadata["old_value"] == "gemini-flash-lite-latest"
    assert row.metadata["new_value"] == "gemini-2.5-pro"
    assert GEMINI not in json.dumps(row.metadata)
    notice = [m for m in mail.outbox if "AI model (Gemini)" in m.subject]
    assert notice and "gemini-2.5-pro" in notice[0].body
    assert "gemini-flash-lite-latest" in notice[0].body and GEMINI not in notice[0].body


def test_use_the_default_removes_the_saved_model(client, admin, key_saved, gemini):
    credentials.save(admin, "ai_model", {"GEMINI_MODEL": "gemini-2.5-pro"}, test=PASSED)
    credentials.forget()
    _mfa(client, admin)
    page = client.get(reverse("keys_service", args=["ai_model"])).content.decode()
    assert 'data-testid="ai-model-default"' in page
    _post(client, {"action": "clear", "confirm": "on"})
    credentials.forget()
    assert ai.current_model() == "gemini-flash-lite-latest"
    assert credentials.get("GEMINI_API_KEY") == GEMINI
    row = AuditEvent.objects.filter(
        action="system.credential_cleared", metadata__service="ai_model"
    ).get()
    assert row.metadata["old_value"] == "gemini-2.5-pro"


def test_removing_the_key_keeps_the_model_and_an_older_saved_model_is_owned(admin, gemini):
    """Before 0.52.0 the model was saved with the key ("ai"): the AI model
    service owns that value now, and removing the key leaves it."""
    from core.models import CredentialChange, CredentialValue

    change = CredentialChange.objects.create(service="ai", kind="set", requested_by=admin)
    for name, value in (("GEMINI_API_KEY", GEMINI), ("GEMINI_MODEL", "gemini-old-saved")):
        CredentialValue.objects.create(
            change=change,
            name=name,
            ciphertext=credentials.seal(value, name, change.pk),
            key_id=credentials.key_id(),
        )
    credentials.forget()
    assert ai.current_model() == "gemini-old-saved"
    assert credentials.portal_names("ai_model") == ["GEMINI_MODEL"]
    assert credentials.portal_names("ai") == ["GEMINI_API_KEY"]
    credentials.clear(admin, "ai")
    credentials.forget()
    assert ai.current_model() == "gemini-old-saved"
    credentials.clear(admin, "ai_model")
    credentials.forget()
    assert ai.current_model() == "gemini-flash-lite-latest"


# --- the board rule (D111) -----------------------------------------------------------------


@pytest.mark.parametrize("level", security_level.LEVELS)
def test_a_model_change_follows_the_same_board_rule_as_the_key(level, admin):
    make_member(board=True)
    make_member(board=True)
    if security_level.current() != level:
        security_level.set_initial(level)
    model_terms = credentials.board_terms(credentials.BY_KEY["ai_model"], admin)
    assert model_terms[:2] == credentials.board_terms(credentials.BY_KEY["ai"], admin)[:2]
    if level == security_level.HIGH:
        assert model_terms[:2] == (1, 0)
    else:
        assert model_terms[:2] == (0, 24)


# --- core/ai.py ----------------------------------------------------------------------------


def test_ai_uses_the_saved_model_else_the_default(admin, settings, monkeypatch):
    settings.GEMINI_MODEL = ""
    assert ai.current_model() == ai.DEFAULT_MODEL == ai.default_model()
    settings.GEMINI_MODEL = "gemini-server-choice"
    assert ai.current_model() == "gemini-server-choice"
    credentials.save(admin, "ai_model", {"GEMINI_MODEL": "gemini-2.5-pro"}, test=PASSED)
    credentials.forget()
    assert ai.current_model() == "gemini-2.5-pro"
    sent = []

    def fake(req, timeout=None):
        sent.append(req.full_url)
        return io.BytesIO(b"{}")

    settings.GEMINI_API_KEY = GEMINI
    monkeypatch.setattr("core.ai.urllib.request.urlopen", fake)
    ai.ping()
    assert sent[-1].endswith("/models/gemini-2.5-pro")


def test_a_stored_value_that_is_not_a_model_id_never_reaches_the_url(settings):
    settings.GEMINI_MODEL = "../../v1/files?x=1"
    assert ai.current_model() == ai.DEFAULT_MODEL
    assert ai.default_model() == ai.DEFAULT_MODEL
