"""D-PRIVACY-POLICY (owner 2026-12-22): one privacy policy anyone can read,
the board's own wording when it saves one, and the services and keeping periods
in use today read from the settings. Fictional data only."""

import re

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from comms.tests.test_sms import w  # noqa: F401 - fixture
from community import privacy_policy
from community.models import CommunityProfile, HelpText
from core.models import FeatureSetting

pytestmark = pytest.mark.django_db


def _text(response) -> str:
    assert response.status_code == 200
    return re.sub(r"\s+", " ", response.content.decode())


def _page(client) -> str:
    return _text(client.get(reverse("privacy_policy")))


def _main(page: str) -> str:
    return page[page.index("<h1>") : page.index("</main>")]


def test_anyone_can_read_it_and_it_holds_no_form(client, w):  # noqa: F811
    page = _page(client)
    for words in (
        "We never sell it",
        "How long we keep it",
        "Who can see it",
        "Your choices",
        "In use today",
        "December 22, 2026",
    ):
        assert words in page, words
    assert "<form" not in page and "<input" not in page
    assert w["owner"].email not in page and "Alpha" not in page
    assert reverse("privacy_policy_edit") not in page
    assert client.post(reverse("privacy_policy"), {"x": "1"}).status_code == 405


def test_it_is_linked_where_people_look(client, w):  # noqa: F811
    link = f'href="{reverse("privacy_policy")}"'
    assert link in _text(client.get(reverse("account_login")))
    assert link in _text(client.get(reverse("text_terms")))
    client.force_login(w["owner"])
    assert link in _text(client.get(reverse("my_profile")))
    assert link in _text(client.get(reverse("help")))


def test_the_board_edits_it_and_every_version_stays(client, w):  # noqa: F811
    client.force_login(w["board"])
    assert reverse("privacy_policy_edit") in _page(client)
    edit = reverse("privacy_policy_edit")
    assert "The short version" in _text(client.get(edit))  # starts from today's wording
    client.post(edit, {"body": "## Ours\n\nWe keep **little**. <script>x()</script>"})
    page = _main(_page(client))
    assert "<h3>Ours</h3>" in page and "<strong>little</strong>" in page
    assert "<script>x()" not in page and "The short version" not in page
    assert "In use today" in page  # the portal's own list always stays
    # Nothing changed: said on the page, with what was typed.
    same = client.post(edit, {"body": "## Ours\n\nWe keep **little**. <script>x()</script>"})
    assert same.status_code == 400 and "Nothing changed" in same.content.decode()
    client.post(edit, {"body": ""})
    assert "The short version" in _page(client)
    assert HelpText.objects.filter(topic=privacy_policy.TOPIC).count() == 2
    saved = AuditEvent.objects.filter(action="privacy.policy_saved").order_by("pk")
    assert [e.metadata for e in saved] == [{"standard": False}, {"standard": True}]
    history = _text(client.get(edit))
    assert "Earlier versions" in history and "&lt;script&gt;x()" in history


def test_a_very_long_policy_is_refused_with_the_words_kept(client, w):  # noqa: F811
    client.force_login(w["board"])
    answer = client.post(
        reverse("privacy_policy_edit"), {"body": "a" * (privacy_policy.MAX_TEXT + 1)}
    )
    assert answer.status_code == 400 and "Please keep it under 20,000" in answer.content.decode()
    assert not HelpText.objects.exists()


def test_only_the_board_edits_it(client, w):  # noqa: F811
    edit = reverse("privacy_policy_edit")
    assert client.get(edit).status_code == 302  # sign-in
    client.force_login(w["owner"])
    assert client.get(edit).status_code == 403
    assert client.post(edit, {"body": "Mine"}).status_code == 403
    assert not HelpText.objects.exists()


def test_clarity_is_named_only_while_it_is_on(client):
    assert "Clarity" not in _page(client)
    profile = CommunityProfile.get()
    profile.clarity_enabled, profile.clarity_project_id = True, "abcd123456"
    profile.save()
    page = _page(client)
    assert "Microsoft Clarity" in page
    assert "https://www.microsoft.com/privacy/privacystatement" in page
    assert "clarity.js" not in page  # never runs on a signed-out page


def test_services_follow_the_settings_and_never_name_the_payment_company(client, monkeypatch):
    names = [name for name, _ in privacy_policy.services()]
    assert "Online payments" not in names and "Text messages" not in names
    FeatureSetting.objects.create(key="sms", enabled=True)
    monkeypatch.setattr("comms.sms.can_send", lambda: True)
    monkeypatch.setattr("payments.services.online_payments_enabled", lambda request=None: True)
    page = _page(client)
    assert "<strong>Online payments</strong>" in page and "<strong>Text messages</strong>" in page
    assert "stripe" not in page.lower()


def test_the_keeping_periods_are_todays_settings(client, settings):
    from community import services
    from core.policy import SYSTEM

    settings.AUDIT_IP_RETENTION_DAYS = 123
    assert "are cleared after 730 days" in _page(client) and "123 days" in _page(client)
    services.set_rule(
        key="retention.former_owner_contact_days",
        value="0",
        citation="Board resolution (test)",
        actor=SYSTEM,
    )
    assert "Kept with the association" in _page(client)


def test_the_boards_email_is_the_contact(client):
    assert "Ask a board member" in _page(client)
    profile = CommunityProfile.get()
    profile.signin_help_contact = "Write to board@example.org"
    profile.save()
    assert "mailto:board@example.org" in _page(client)
