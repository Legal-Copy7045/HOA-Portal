"""Microsoft Clarity on the pages where owners set up their account
(D-CLARITY-SIGNUP, owner 2026-12-22: "Can we have clarity pick up the
onboarding pages?"): a closed list of pages, each only in a state that holds
no code, password, passkey, app key or recovery code. Fictional data only.
"""

from __future__ import annotations

import html
import re
from pathlib import Path
from unittest import mock

import pytest
from django.conf import settings as dj_settings
from django.core import mail
from django.template.loader import render_to_string
from django.urls import reverse

from accounts.models import User
from accounts.tests.test_home_signup import _invs, _print
from accounts.tests.test_rollout import _owner, _pdf_code
from community import clarity
from community.models import CommunityProfile, Role
from community.tests.factories import LotFactory, make_member
from community.tests.test_clarity_masking import PROJECT, _unmasked
from core import features
from core.scoping import system_access

pytestmark = pytest.mark.django_db

HOME = "17 Imaginary Heron Way"
MORGAN, CASEY = "Morgan Fictional (demo)", "Casey Fictional (demo)"
EMAIL = "morgan@example.com"
NOTE = 'data-testid="clarity-note"'


def _set(*, enabled=True, masking=clarity.WORDING):
    CommunityProfile.objects.update_or_create(
        pk=CommunityProfile.get().pk,
        defaults={
            "clarity_enabled": enabled,
            "clarity_project_id": PROJECT,
            "clarity_masking": masking,
        },
    )


@pytest.fixture
def letter(client):
    """A printed letter for a home with two owners: (code, Morgan, Casey)."""
    board = make_member(board=True)
    features.set_feature("paper_invitations", True, actor=board)
    lot = LotFactory(street_address=HOME)
    morgan, casey = _owner(MORGAN, "", lot), _owner(CASEY, "", lot)
    code = _pdf_code(_print(client, board, [morgan, casey]))
    _set()
    return code, morgan, casey


def _page(response) -> str:
    return response.content.decode()


def _recorded(response) -> bool:
    body = _page(response)
    loaded = "js/clarity.js" in body
    # The script, the masking, the policy and the notice always go together.
    assert loaded == ('data-clarity-mask="True"' in body)
    assert loaded == ("clarity.ms" in response.get("Content-Security-Policy", ""))
    if not loaded:
        assert "data-clarity" not in body and NOTE not in body
    return loaded


def _safe(response, *records) -> set[str]:
    """Recorded, says so, and nothing unmasked holds a field or a record."""
    assert _recorded(response)
    body = _page(response)
    assert NOTE in body and reverse("privacy_policy") in body
    parsed = _unmasked(body)
    assert parsed.fields_inside == 0
    texts = {" ".join(html.unescape(i["text"]).split()) for i in parsed.found}
    for record in (*records, "$", "@"):
        assert not any(record in t for t in texts), (record, texts)
    # Clarity sends these attributes as they are, whatever is masked.
    for name in ("id", "class", "action", "name"):
        for value in re.findall(rf'\s{name}="([^"]*)"', body):
            for record in records:
                assert record not in html.unescape(value), (name, value)
    return texts


# --- A homeowner's sign-up from a printed letter, page by page -----------------------------


def test_a_homeowners_sign_up_page_by_page(client, letter):
    code, morgan, _casey = letter
    records = (MORGAN, "Morgan", CASEY, "Casey", HOME, EMAIL, code)

    # Typing the letter's code: never.
    assert not _recorded(client.get(reverse("invite_code")))
    client.post(reverse("invite_code"), {"code": code})

    texts = _safe(client.get(reverse("invite_who")), *records)
    assert "Which owner are you?" in texts
    client.post(reverse("invite_who"), {"owner": str(_invs(morgan)[0].pk)})

    texts = _safe(client.get(reverse("invite_accept")), *records)
    assert {"Activate your account", "Your email address"} <= texts

    # The box for the emailed code: neither the answer to the form nor a reload.
    response = client.post(reverse("invite_accept"), {"step": "email", "email": EMAIL})
    assert "Code from the email" in _page(response) and not _recorded(response)
    response = client.get(reverse("invite_accept"))
    assert "Code from the email" in _page(response) and not _recorded(response)

    number = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
    # The right code makes the login: nothing more to press (#670).
    response = client.post(reverse("invite_accept"), {"step": "code", "code": number})
    assert response["Location"] == reverse("mfa_index")

    texts = _safe(client.get(reverse("mfa_index")), *records)
    assert {"How would you like to sign in?", "A passkey", "An authenticator app"} <= texts

    # Adding a way to sign in: never.
    for name in ("mfa_add_webauthn", "mfa_activate_totp", "mfa_phone_setup"):
        assert not _recorded(client.get(reverse(name))), name

    # Once there is one: recovery codes, then the Sign-in and security page.
    from community.tests.factories import enroll_totp

    enroll_totp(User.objects.get(email=EMAIL))
    response = client.get(reverse("mfa_index"))
    assert response.status_code == 200 and "recovery codes" in _page(response)
    assert not _recorded(response)
    for name in ("mfa_view_recovery_codes", "mfa_generate_recovery_codes"):
        assert not _recorded(client.get(reverse(name))), name


def test_the_invitation_link_and_a_dead_link_are_never_recorded(client, letter):
    response = client.get(reverse("invite_landing", args=["made-up-token"]))
    assert response.status_code == 404 and not _recorded(response)
    response = client.get(reverse("invite_accept"))  # nothing in the session
    assert response.status_code == 404 and not _recorded(response)
    assert not _recorded(client.get(reverse("account_setup_expired")))


def test_strict_shows_no_wording_and_off_loads_nothing(client, letter):
    code, *_ = letter
    client.post(reverse("invite_code"), {"code": code})
    _set(masking=clarity.STRICT)
    response = client.get(reverse("invite_who"))
    assert _recorded(response) and "data-clarity-unmask" not in _page(response)
    _set(enabled=False)
    assert not _recorded(client.get(reverse("invite_who")))


def test_an_address_with_a_query_string_is_never_recorded(client, letter):
    code, *_ = letter
    client.post(reverse("invite_code"), {"code": code})
    assert not _recorded(client.get(reverse("invite_who") + "?q=Morgan"))


# --- Never a board, staff or recent role holder's sign-up ------------------------------------


def _signing_up(client, person):
    """An open sign-up session for this person's emailed invitation."""
    from accounts import services

    board = make_member(board=True)
    invitation = services.create_invitation(person=person, actor=board, send_email=False)
    with mock.patch("accounts.services.secrets.token_urlsafe", return_value="t" * 43):
        assert services.send_invitation_email(invitation.pk)
    client.get(reverse("invite_landing", args=["t" * 43]))
    return client.get(reverse("invite_accept"))


def test_an_emailed_invitation_is_recorded_for_an_owner(client):
    _set()
    person = _owner(MORGAN, EMAIL, LotFactory(street_address=HOME))
    response = _signing_up(client, person)
    assert response.status_code == 200
    _safe(response, MORGAN, HOME, EMAIL)


def test_a_role_holders_sign_up_is_never_recorded(client):
    from community import services
    from community.models import AppointedBy
    from community.tests.factories import days_ago
    from core.policy import SYSTEM

    _set()
    person = _owner(MORGAN, EMAIL, LotFactory(street_address=HOME))
    services.grant_role(
        person=person,
        role=Role.ARC_REVIEWER,
        start_date=days_ago(10),
        appointed_by=AppointedBy.BOARD,
        actor=SYSTEM,
    )
    response = _signing_up(client, person)
    assert response.status_code == 200 and not _recorded(response)
    client.post(reverse("invite_accept"), {"step": "passwordless"})
    response = client.get(reverse("mfa_index"))
    assert "How would you like to sign in?" in _page(response)
    assert not _recorded(response)


@pytest.mark.parametrize("via", ["reset", "recovery"])
def test_a_reset_or_recovery_is_never_recorded(client, via):
    _set()
    person = _owner(MORGAN, EMAIL, LotFactory())
    _signing_up(client, person)
    client.post(reverse("invite_accept"), {"step": "passwordless"})
    assert _recorded(client.get(reverse("mfa_index")))
    from accounts import enrollment

    session = client.session
    session[enrollment.VIA_KEY] = via
    session.save()
    assert not _recorded(client.get(reverse("mfa_index")))


@pytest.mark.parametrize("name", ["privacy_policy", "text_terms"])
def test_nothing_else_loads_until_the_sign_in_is_set_up(client, name):
    """Stand-in review SIR-501: a link away from the set-up pages."""
    _set()
    person = _owner(MORGAN, EMAIL, LotFactory())
    _signing_up(client, person)
    client.post(reverse("invite_accept"), {"step": "passwordless"})
    assert not _recorded(client.get(reverse(name)))
    from community.tests.factories import enroll_totp

    enroll_totp(User.objects.get(email=EMAIL))
    assert not _recorded(client.get(reverse(name)))  # the window is still open
    client.post(reverse("account_setup_done"))
    assert "js/clarity.js" in _page(client.get(reverse(name)))


@pytest.mark.parametrize("name", ["config_export", "setup_import", "my_profile"])
def test_the_passphrase_and_texted_code_pages_are_excluded(name):
    from types import SimpleNamespace

    from django.urls import resolve

    match = resolve(reverse(name))
    assert clarity.page_excluded(SimpleNamespace(resolver_match=match, META={})), name


# --- Fails closed ------------------------------------------------------------------------------


def test_the_list_of_sign_up_pages_is_closed(rf):
    """Changing it is a security decision: docs/claude/security.md."""
    assert {"invite_who", "invite_accept", "mfa_index"} == clarity.SIGNUP_PAGES


def test_the_mark_counts_only_on_a_listed_page(rf):
    from types import SimpleNamespace

    from django.contrib.auth.models import AnonymousUser

    def loads(name, *, marked=True, **kwargs):
        request = rf.get("/x/")
        request.user = AnonymousUser()
        request.resolver_match = SimpleNamespace(url_name=name, args=(), kwargs=kwargs, func=None)
        if marked:
            clarity.allow_signup(request)
        return bool(clarity.project_for(request))

    _set()
    assert loads("invite_who")
    assert not loads("invite_who", marked=False)
    assert not loads("invite_who", slug="abc")
    for name in ("invite_code", "invite_landing", "account_login", "signup_not_me", "mfa_index"):
        assert not loads(name), name


# --- The setup wizard ---------------------------------------------------------------------------


@pytest.fixture
def owner(client):
    user = make_member(lots=[LotFactory(street_address=HOME)])
    with system_access("test"):
        user.person.display_name = MORGAN
        user.person.save()
    client.force_login(user)
    _set()
    return user


def test_the_wizard_shows_its_wording_and_masks_the_records(client, owner):
    seen = set()
    for step in ("home", "reach", "pay", "done"):
        response = client.get(reverse("owner_setup_step", args=[step]))
        seen |= _safe(response, MORGAN, "Morgan", HOME, owner.email)
    assert {"Welcome", "How should we reach you?", "Continue", "Skip for now"} <= seen
    assert {"By email", "By mail", "Almost done"} <= seen


def test_the_paying_step_never_unmasks_an_amount_or_who_pays(client, owner):
    from community import owner_setup_views as views

    cards = [
        {
            "method": "bank",
            "set_up_with": "bank account",
            "total_cents": 98765,
            "fee_cents": 432,
            "hoa_cost_cents": 321,
            "stripe_method": "us_bank_account",
            "cheapest": True,
        }
    ]
    base = {**views._pay_context(mock.Mock(user=owner)), "show_costs": True, "can_autopay": True}
    amounts = ("987", "4.32", "3.21")
    ctx = {**base, "cards": cards, "covered": None}
    with mock.patch.dict(views._STEP_CONTEXT, {"pay": lambda request: ctx}):
        response = client.get(reverse("owner_setup_step", args=["pay"]))
    assert "$987.65" in _page(response)
    assert {"Bank account", "Set up"} <= _safe(response, MORGAN, HOME, *amounts)
    ctx = {**base, "covered": {"who": "Casey", "kind": "bank account"}}
    with mock.patch.dict(views._STEP_CONTEXT, {"pay": lambda request: ctx}):
        response = client.get(reverse("owner_setup_step", args=["pay"]))
    assert "Casey already set up" in _page(response)
    texts = _safe(response, "Casey", HOME)
    assert not any("bank account" in t.lower() for t in texts)


def test_a_waiting_text_code_keeps_it_off(client, owner):
    from types import SimpleNamespace

    assert _recorded(client.get(reverse("owner_setup_step", args=["reach"])))
    waiting = SimpleNamespace(number="+15005550006")
    with (
        mock.patch("comms.sms.pending", return_value=waiting),
        mock.patch("community.owner_setup.texts_offered", return_value=True),
    ):
        response = client.get(reverse("owner_setup_step", args=["reach"]))
        assert 'id="id_text_code"' in _page(response) and not _recorded(response)


# --- What Clarity's masking leaves out, and what people are told --------------------------------


def test_the_loader_hides_the_title_and_the_page_before_first():
    script = (Path(dj_settings.BASE_DIR) / "static/js/clarity.js").read_text()
    load = script.index("document.head.appendChild(tag)")
    for step in ('readsEmpty(document, "referrer")', 'readsEmpty(document, "title"'):
        assert script.index(step) < load
    assert script.index("hideFields(document)") < load
    # A tapped email or phone link, or one to another site (stand-in review SIR-1001).
    assert script.index("if (!hideTappedLinks()) { return; }") < load
    assert 'field.setAttribute("data-private", "hidden")' in script
    assert 'document.title !== "" || document.referrer !== ""' in script


def test_the_pages_that_describe_clarity_say_what_is_covered(client):
    _set()
    policy = html.unescape(_page(client.get(reverse("privacy_policy"))))
    part = policy.split('id="page-recordings"')[1].split("</section>")[0]
    for words in (
        "activate their account",
        "you agree to this recording",
        "Each of those pages links to this policy",
        "What is hidden",
        "What is never recorded",
        "type or see a code, password or passkey",
    ):
        assert words in part
    assert "sign up" not in part and "sign-up" not in part
    assert "before you sign in" not in policy
    assert (
        "after you sign in."
        not in policy.split("## Cookies")[-1].split("service named there sets")[-1][:80]
    )
    client.force_login(make_member(board=True, lots=[LotFactory()]))
    page = html.unescape(_page(client.get(reverse("clarity_settings"))))
    assert "It covers activating and setting up an account" in page
    assert "never loaded before sign-in" not in page
    page = html.unescape(_page(client.get(reverse("help"))))
    assert "some of the pages for activating and setting up an account included" in page
    page = html.unescape(_page(client.get(reverse("setup_step", args=["site_use"]))))
    assert "It covers activating and setting up an account" in page


def test_the_pages_right_after_activating_carry_the_line_too(client):
    """Stand-in review SIR-1003: the welcome and getting-started pages."""
    _set()
    client.force_login(make_member(lots=[LotFactory()]))
    for name in ("welcome", "getting_started", "getting_started_flow"):
        response = client.get(reverse(name), follow=True)
        assert _recorded(response) and NOTE in _page(response), name


def test_page_recordings_stay_in_a_boards_own_policy_and_go_when_off(client):
    """Owner 2026-12-23: the agreement is in the policy whoever wrote the rest."""
    from community import privacy_policy

    part, address = 'id="page-recordings"', reverse("privacy_policy")
    assert part not in _page(client.get(address))
    _set()
    board = make_member(board=True, lots=[LotFactory()])
    privacy_policy.save("Our own words.", actor=board)
    page = _page(client.get(address))
    assert "Our own words." in page and part in page
    note = render_to_string("partials/clarity_note.html", {"clarity_id": "abcd1234"})
    assert "recordings-since" not in page  # set without the settings page: not known
    with system_access("test"):
        clarity.save(enabled=False, project_id=PROJECT, actor=board)
        clarity.save(enabled=True, project_id=PROJECT, actor=board)
    assert "recordings-since" in _page(client.get(address))
    words = " ".join(re.sub(r"<[^>]+>", "", note).split())
    assert words == "By using this portal you agree to the privacy policy."  # owner 2026-12-30
    assert f'<a href="{address}">privacy policy</a>' in note and "fine-print" in note


def test_a_boards_own_policy_is_flagged_on_the_settings_page(client):
    """Stand-in review SIR-503: its Cookies part may still say otherwise."""
    from community import privacy_policy

    board = make_member(board=True, lots=[LotFactory()])
    client.force_login(board)
    flag = 'data-testid="clarity-own-policy"'
    assert flag not in _page(client.get(reverse("clarity_settings")))
    privacy_policy.save("Our own words.", actor=board)
    assert flag in _page(client.get(reverse("clarity_settings")))
