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


def _publish(client, body, version=None):
    if version is None:
        version = privacy_policy.version()
    return client.post(reverse("privacy_policy_edit"), {"body": body, "version": version})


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
        "December 23, 2026",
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
    _publish(client, "## Ours\n\nWe keep **little**. <script>x()</script>")
    page = _main(_page(client))
    assert "<h3>Ours</h3>" in page and "<strong>little</strong>" in page
    assert "<script>x()" not in page and "The short version" not in page
    assert "In use today" in page  # the portal's own list always stays
    # Nothing changed: said on the page, with what was typed.
    same = _publish(client, "## Ours\n\nWe keep **little**. <script>x()</script>")
    assert same.status_code == 400 and "Nothing changed" in same.content.decode()
    _publish(client, "")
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
    assert "Microsoft Clarity" in page and "store nothing for advertising" in page
    assert "https://www.microsoft.com/privacy/privacystatement" in page
    assert "clarity.js" not in page  # never runs on a signed-out page


def test_services_follow_the_settings_and_never_name_the_payment_company(client, monkeypatch):
    assert [name for name, _ in privacy_policy.services()] == [
        "Hosting, network security and email"
    ]
    FeatureSetting.objects.create(key="sms", enabled=True)
    monkeypatch.setattr("comms.sms.can_send", lambda: True)
    monkeypatch.setattr("payments.services.online_payments_enabled", lambda request=None: True)
    page = _page(client)
    assert "<strong>Online payments</strong>" in page and "<strong>Text messages</strong>" in page
    assert "stripe" not in page.lower()


def test_files_backups_and_the_bank_feed_are_listed_when_set_up(monkeypatch):
    monkeypatch.setattr("core.file_store.on_r2", lambda: True)
    monkeypatch.setattr("core.offsite.configured", lambda: True)
    monkeypatch.setattr(privacy_policy, "_bank_feed_on", lambda: True)
    names = {name for name, _ in privacy_policy.services()}
    assert {"File storage", "Backups", "Bank records"} <= names


def test_any_configured_bank_connection_counts(monkeypatch):
    monkeypatch.setattr("ledger.bankfeeds.connections.live", lambda: ["one", "two"])
    monkeypatch.setattr("ledger.bankfeeds.connections.configured", lambda conn: conn == "two")
    FeatureSetting.objects.update_or_create(key="bank_feeds", defaults={"enabled": True})
    assert privacy_policy._bank_feed_on() is True
    FeatureSetting.objects.filter(key="bank_feeds").update(enabled=False)
    assert privacy_policy._bank_feed_on() is False


def test_a_newer_version_is_never_replaced_unseen(client, w):  # noqa: F811
    client.force_login(w["board"])
    opened = privacy_policy.version()
    _publish(client, "First version")
    second = _publish(client, "Second version", version=opened)
    page = second.content.decode()
    assert second.status_code == 400 and "Someone else published" in page
    assert "Second version" in page  # what was typed is kept
    assert privacy_policy.body() == "First version"
    _publish(client, "Both versions")
    assert privacy_policy.body() == "Both versions"


def test_the_date_is_the_shown_wordings_own(client, w, monkeypatch):  # noqa: F811
    import datetime

    from django.utils import timezone

    client.force_login(w["board"])
    _publish(client, "Ours")
    later = timezone.localdate() + datetime.timedelta(days=30)
    monkeypatch.setattr(privacy_policy, "STANDARD_DATE", later)
    assert privacy_policy.updated_on() == timezone.localdate()
    _publish(client, "")
    assert privacy_policy.updated_on() == later


def test_it_opens_half_way_through_setting_up_a_sign_in(client):
    from community.tests.factories import UserFactory

    client.force_login(UserFactory())  # no passkey or app yet
    for name in ("privacy_policy", "text_terms"):
        assert client.get(reverse(name)).status_code == 200, name


def test_the_letters_contact_is_never_made_public(client, db):
    """0.162 review EXP-002: only the sign-in help contact, already public."""
    profile = CommunityProfile.get()
    profile.signin_help_contact, profile.letter_contact = "", "Bookkeeper casey@example.com"
    profile.save()
    assert "casey@example.com" not in client.get(reverse("privacy_policy")).content.decode()
    profile.signin_help_contact = "Email board@example.com"
    profile.save()
    assert "board@example.com" in client.get(reverse("privacy_policy")).content.decode()


def test_a_help_contact_without_an_email_is_shown(client, db):
    """SIR-510: a phone number or a name, as the texting terms show it."""
    profile = CommunityProfile.get()
    profile.signin_help_contact = "Call the board at 215-555-0100"
    profile.save()
    assert "Contact us: Call the board at 215-555-0100" in _page(client)


def test_nobody_is_sent_to_a_help_page_that_refuses_them(client, w):  # noqa: F811
    """0.162 CI PAGE-2321: with no contact set, a former owner's link gave a 403."""
    from core.tests.test_nav_streamline import role_users

    profile = CommunityProfile.get()
    profile.signin_help_contact = ""
    profile.save()
    link = f'href="{reverse("help")}"'
    assert link not in _main(_page(client))  # nobody signed in
    shown = {}
    for role, user in role_users(w["board"]).items():
        client.force_login(user)
        shown[role] = link in _main(_page(client))
        opens = client.get(reverse("help")).status_code == 200
        assert shown[role] == opens, role
    assert shown["owner"] and not shown["former_owner"]
    FeatureSetting.objects.update_or_create(key="owner_help", defaults={"enabled": False})
    client.force_login(w["owner"])
    assert link not in _main(_page(client))


def test_the_note_of_who_is_using_the_portal_is_in_the_policy():
    """D-BUSY keeps the latest moment of use of each signed-in browser for half an hour."""
    from core import busy

    assert "about half an hour" in privacy_policy.STANDARD
    assert busy.KEEP.total_seconds() == 30 * 60
    assert dict(privacy_policy.periods())["When you last used the portal"].startswith("About half")
