"""Finish a change after the fresh passkey or app check (owner 2026-12-02:
"If I change something and it asks me to passkey in, it should save what I
set it to be, and not make me set it again").

A POST refused for want of a fresh check keeps its safe fields in the session
(never the CSRF token, a secret or a file), the check returns to
``confirm/resume/<id>/``, which posts them again with a new CSRF token, once,
for the same login and session, only after a check passed since."""

from __future__ import annotations

import json
import re
import time
from html import unescape
from urllib.parse import parse_qs, urlsplit

import pytest
from django.core.exceptions import PermissionDenied
from django.test import Client
from django.urls import reverse

from community.models import Role
from community.tests.factories import make_member
from core import approval_rules as ar
from core import credentials, fresh_mfa, fresh_resume, security_level
from core.credential_checks import TestResult as Result

pytestmark = pytest.mark.django_db

GEMINI = "TESTONLY-gemini-key-000000000000"  # nosec B105 - fictional
NEW_KEY = "TESTONLY-gemini-key-111111111111"  # nosec B105 - fictional
CHECK = {"check": "keys-confirmed"}


def _sign_in(client, user, *, age=None):
    """Signed in; ``age`` seconds since the last passkey or app check (None: none)."""
    client.force_login(user)
    session = client.session
    session[fresh_mfa.SESSION_KEY] = (
        []
        if age is None
        else [{"method": "mfa", "type": "totp", "at": time.time() - age, "reauthenticated": True}]
    )
    session.save()


def _pass_check(client):
    """The passkey or app check just passed in this session."""
    session = client.session
    entries = list(session.get(fresh_mfa.SESSION_KEY) or [])
    entries.append({"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True})
    session[fresh_mfa.SESSION_KEY] = entries
    session.save()


def _resume_url(response) -> str:
    """The prompt's ``next``: the resume page."""
    assert response.status_code == 302, response.status_code
    query = parse_qs(urlsplit(response["Location"]).query)
    (nxt,) = query["next"]
    assert nxt.startswith("/confirm/resume/"), nxt
    return nxt


def _hidden(page: str) -> list[tuple[str, str]]:
    form = page.split('id="fresh-resume-form"', 1)[1].split("</form>", 1)[0]
    return [
        (unescape(n), unescape(v))
        for n, v in re.findall(r'<input type="hidden" name="([^"]*)" value="([^"]*)"', form)
    ]


def _action(page: str) -> str:
    return unescape(re.search(r'<form method="post" action="([^"]*)" id="fresh-resume', page)[1])


def _resubmit(client, page: str):
    data: dict[str, list[str]] = {}
    for name, value in _hidden(page):
        data.setdefault(name, []).append(value)
    return client.post(_action(page), data)


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture
def admin():
    return make_member(roles=[Role.SYSADMIN])


# --- A setting refused by its service (the middleware) ------------------------------------


def test_lowering_the_level_is_kept_through_the_check_and_saved_as_typed(client, board):
    _sign_in(client, board, age=3600)  # signed in long ago: not fresh
    page = reverse("security_level")
    response = client.post(page, {"level": "low"}, HTTP_REFERER="http://testserver" + page)
    url = _resume_url(response)
    assert security_level.current() == "medium" and security_level.pending_lowering() is None
    # Nothing typed is lost; the refusal is not shown, the check is asked.
    kept = client.session[fresh_resume.SESSION_KEY]
    assert kept["fields"] == [["level", ["low"]]] and kept["path"] == page
    assert kept["back"] == page and not kept["stripped"]

    _pass_check(client)
    shown = client.get(url)
    assert shown.status_code == 200
    html = shown.content.decode()
    assert "Finish saving your change" in html and "Level" in html
    assert ("level", "low") in _hidden(html) and _action(html) == page
    assert "csrfmiddlewaretoken" in html  # a new token, not the old one
    assert 'src="/static/js/fresh-resume.js"' in html and "<script>" not in html
    assert fresh_resume.SESSION_KEY not in client.session  # used once

    done = _resubmit(client, html)
    assert done.status_code == 302
    assert security_level.current() == "low" or security_level.pending_lowering() is not None
    # The same page again: gone.
    again = client.get(url)
    assert again.status_code == 302 and again["Location"] == "/"


def test_a_board_permissions_proposal_is_kept_and_saved(client, board):
    from core import board_matrix
    from core.models import BoardPermissionMatrix

    BoardPermissionMatrix.objects.create(narrowed={"violation.decide": ["treasurer"]})
    _sign_in(client, board, age=3600)
    page = reverse("board_permissions")
    response = client.post(page, {"all": "1"}, HTTP_REFERER="http://testserver" + page)
    url = _resume_url(response)
    assert board_matrix.pending() is None
    _pass_check(client)
    html = client.get(url).content.decode()
    assert ("all", "1") in _hidden(html)
    _resubmit(client, html)
    waiting = board_matrix.pending()
    assert waiting is not None or board_matrix.current() == {}
    if waiting is not None:
        assert board_matrix.clean(waiting.payload.get("narrowed")) == {}


# --- Keys and connections (fresh_mfa.ask) -------------------------------------------------


@pytest.fixture
def gemini(admin, monkeypatch, settings):
    settings.GEMINI_MODEL = "gemini-flash-lite-latest"
    credentials.save(admin, "ai", {"GEMINI_API_KEY": GEMINI})
    credentials.forget()
    monkeypatch.setattr(
        "core.credential_checks.run", lambda *a, **k: Result(True, "ok", "Fake accepted it.")
    )


def test_a_keys_page_plain_setting_is_saved_after_the_check(client, admin, gemini):
    _sign_in(client, admin, age=3600)
    page = reverse("keys_service", args=["ai_model"])
    data = {**CHECK, "action": "save", "GEMINI_MODEL": "gemini-2.5-pro", "confirm": "on"}
    url = _resume_url(client.post(page, data, HTTP_REFERER="http://testserver" + page))
    assert credentials.get("GEMINI_MODEL") == "gemini-flash-lite-latest"
    _pass_check(client)
    html = client.get(url).content.decode()
    assert ("GEMINI_MODEL", "gemini-2.5-pro") in _hidden(html)
    assert _resubmit(client, html).status_code == 302
    credentials.forget()
    assert credentials.get("GEMINI_MODEL") == "gemini-2.5-pro"
    assert credentials.get("GEMINI_API_KEY") == GEMINI


def test_a_typed_secret_is_never_kept_and_the_page_asks_for_it_again(client, admin, gemini):
    _sign_in(client, admin, age=3600)
    page = reverse("keys_service", args=["ai"])
    data = {**CHECK, "action": "save", "GEMINI_API_KEY": NEW_KEY, "confirm": "on"}
    url = _resume_url(client.post(page, data, HTTP_REFERER="http://testserver" + page))
    raw = json.dumps(dict(client.session.items()))
    assert NEW_KEY not in raw and "GEMINI_API_KEY" not in raw
    assert "csrfmiddlewaretoken" not in json.dumps(client.session[fresh_resume.SESSION_KEY])
    assert client.session[fresh_resume.SESSION_KEY]["stripped"] is True

    _pass_check(client)
    response = client.get(url)
    assert response.status_code == 302 and response["Location"] == page  # never auto-posted
    shown = client.get(page).content.decode()
    assert "Enter the key again and save" in shown
    credentials.forget()
    assert credentials.get("GEMINI_API_KEY") == GEMINI  # nothing was saved


def test_a_plain_field_is_filled_in_again_beside_a_secret(client, admin, gemini):
    _sign_in(client, admin, age=3600)
    page = reverse("keys_service", args=["ai_model"])
    data = {**CHECK, "action": "save", "GEMINI_MODEL": "gemini-2.5-pro", "x_token": "t0k"}  # nosec B105 - fictional
    url = _resume_url(client.post(page, data, HTTP_REFERER="http://testserver" + page))
    assert "t0k" not in json.dumps(dict(client.session.items()))
    _pass_check(client)
    client.get(url)
    shown = client.get(page).content.decode()
    assert 'value="gemini-2.5-pro"' in shown and "Enter the key again" in shown


def test_names_that_may_hold_a_secret_and_uploads_are_never_kept(rf, board):
    from django.contrib.sessions.backends.db import SessionStore
    from django.core.files.uploadedfile import SimpleUploadedFile

    request = rf.post(
        "/x/",
        {
            "csrfmiddlewaretoken": "abc",
            "new_password": "p",  # nosec B105
            "client_secret": "s",  # nosec B105
            "otp": "1",
            "routing": "0",
            "card_number": "4",
            "bank_account_number": "9",
            "passphrase": "pp",  # nosec B105
            "level": "low",
            "doc": SimpleUploadedFile("a.txt", b"x"),
        },
    )
    request.user = board
    request.session = SessionStore()
    record = fresh_resume.keep(request, "/x/")
    assert record["fields"] == [["level", ["low"]]] and record["stripped"]
    # A view marked sensitive_post_parameters() with no list: nothing is kept.
    request.sensitive_post_parameters = "__ALL__"
    assert fresh_resume.keep(request, "/x/")["fields"] == []


# --- Security --------------------------------------------------------------------------------


def _kept(client, user):
    _sign_in(client, user, age=3600)
    page = reverse("security_level")
    return _resume_url(client.post(page, {"level": "low"}, HTTP_REFERER="http://testserver" + page))


def test_another_login_or_another_session_cannot_use_the_id(client, board):
    url = _kept(client, board)
    other = Client()
    _sign_in(other, make_member(board=True), age=0)
    response = other.get(url)
    assert response.status_code == 302 and response["Location"] == "/"
    same_user_other_session = Client()
    _sign_in(same_user_other_session, board, age=0)
    assert same_user_other_session.get(url)["Location"] == "/"
    # Signed out: the sign-in page, nothing shown.
    assert Client().get(url)["Location"].startswith(reverse("account_login"))
    assert fresh_resume.SESSION_KEY in client.session  # the owner's is untouched


def test_an_expired_change_goes_back_to_the_page_with_a_note(client, board):
    url = _kept(client, board)
    session = client.session
    record = session[fresh_resume.SESSION_KEY]
    record["created"] -= fresh_resume.MAX_SECONDS + 1
    session[fresh_resume.SESSION_KEY] = record
    session.save()
    _pass_check(client)
    response = client.get(url, follow=True)
    assert response.redirect_chain[0][0] == reverse("security_level")
    assert "kept for a few minutes only" in response.content.decode()
    assert fresh_resume.SESSION_KEY not in client.session
    assert security_level.pending_lowering() is None


def test_kept_no_longer_than_the_confirm_window(rf, board):
    from django.contrib.sessions.backends.db import SessionStore

    request = rf.post("/x/", {"level": "low"})
    request.user = board
    request.session = SessionStore()
    assert fresh_resume.keep(request, None)["ttl"] == min(
        fresh_mfa.window_seconds(request), fresh_resume.MAX_SECONDS
    )


def test_nothing_is_posted_without_a_check_after_the_change(client, board):
    url = _kept(client, board)
    response = client.get(url)  # the check was cancelled: straight here
    assert response.status_code == 302
    assert urlsplit(response["Location"]).path.startswith("/accounts/")
    assert fresh_resume.SESSION_KEY in client.session  # still kept until it expires
    # A check older than the change does not count either.
    session = client.session
    session[fresh_mfa.SESSION_KEY] = [
        {
            "method": "mfa",
            "type": "totp",
            "at": session[fresh_resume.SESSION_KEY]["created"] - 1,
            "reauthenticated": True,
        }
    ]
    session.save()
    assert client.get(url).status_code == 302


def test_only_a_same_site_page_this_portal_serves_is_posted_to(client, board):
    url = _kept(client, board)
    _pass_check(client)
    original = dict(client.session[fresh_resume.SESSION_KEY])
    for path in ("https://evil.example/x", "//evil.example/x", "/no/such/page/", url):
        session = client.session
        session[fresh_resume.SESSION_KEY] = {**original, "path": path, "back": path}
        session.save()
        response = client.get(url)
        assert response.status_code == 302 and response["Location"] == "/", path
        assert fresh_resume.SESSION_KEY not in client.session


def test_the_resubmission_is_authorized_by_the_view_as_always(client, board):
    """The page only posts: a path the person may not post to refuses it."""
    owner = make_member()
    _sign_in(client, owner, age=3600)
    page = reverse("security_level")
    assert client.post(page, {"level": "low"}).status_code == 403
    assert fresh_resume.SESSION_KEY not in client.session  # refused before any check
    # A board member's kept change pointed at a sysadmin's page: refused there.
    url = _kept(client, board)
    _pass_check(client)
    session = client.session
    keys = reverse("keys_service", args=["ai_model"])
    session[fresh_resume.SESSION_KEY] = {**session[fresh_resume.SESSION_KEY], "path": keys}
    session.save()
    html = client.get(url).content.decode()
    assert _action(html) == keys
    assert _resubmit(client, html).status_code == 403


def test_the_resubmission_carries_a_new_csrf_token(board):
    csrf = Client(enforce_csrf_checks=True)
    _sign_in(csrf, board, age=3600)
    page = reverse("security_level")
    html = csrf.get(page).content.decode()
    token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', html)[1]
    response = csrf.post(
        page,
        {"level": "low", "csrfmiddlewaretoken": token},
        HTTP_REFERER="http://testserver" + page,
    )
    url = _resume_url(response)
    _pass_check(csrf)
    resume = csrf.get(url).content.decode()
    new = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', resume)[1]
    assert ("csrfmiddlewaretoken", token) not in _hidden(resume)
    data = {"level": "low", "csrfmiddlewaretoken": new}
    assert csrf.post(page, data).status_code == 302
    assert security_level.current() == "low" or security_level.pending_lowering() is not None


def test_a_demo_switched_session_is_refused_as_today(client, board, monkeypatch):
    url = _kept(client, board)
    _pass_check(client)
    monkeypatch.setattr("core.demo_mode.switched", lambda request=None: True)
    assert client.get(url).status_code == 403
    with pytest.raises(PermissionDenied):
        fresh_mfa.ask(type("R", (), {"method": "POST"})())


def test_after_a_sign_in_ends_a_post_is_not_kept(client, board):
    page = reverse("security_level")
    response = client.post(page, {"level": "low"}, HTTP_REFERER="http://testserver" + page)
    assert response["Location"].startswith(reverse("account_login"))
    assert fresh_resume.SESSION_KEY not in client.session


def test_one_waiting_change_per_session(client, board):
    first = _kept(client, board)
    page = reverse("security_level")
    second = _resume_url(
        client.post(page, {"level": "low"}, HTTP_REFERER="http://testserver" + page)
    )
    assert first != second
    _pass_check(client)
    assert client.get(first)["Location"] == "/"
    assert client.get(second).status_code == 200


@pytest.mark.parametrize(("window", "asks"), [(None, False), (60, True)])
def test_a_check_too_old_for_the_rules_own_window_asks_again(client, board, window, asks):
    """#456: fresh for the community, stale for the rule (its own minutes are
    shorter): the refusal used to stay an error with no way to check again."""
    from django.contrib.messages.storage.fallback import FallbackStorage
    from django.http import HttpResponse
    from django.test import RequestFactory

    _sign_in(client, board, age=120)
    request = RequestFactory().post("/x/", {"note": "Fictional"})
    request.user, request.session = board, client.session
    request._messages = FallbackStorage(request)
    assert fresh_mfa.is_fresh(request)
    fresh_mfa.refusal(request, seconds=window)
    response = fresh_resume.after_refusal(request, HttpResponse("refused"))
    assert (response.status_code == 302) is asks


def test_a_feature_switch_that_goes_stale_midway_asks_again(client, board, monkeypatch):
    """#456: between the page's own check and the service's."""
    from core import features

    def stale(*args, **kwargs):
        raise features.FreshCheckNeeded()

    _sign_in(client, board, age=1)
    monkeypatch.setattr(features, "set_feature", stale)
    key = next(k for k in features.BY_KEY if k not in features.SECURITY_FEATURES)
    response = client.post(reverse("feature_settings"), {"feature": key, "enabled": "on"})
    assert "/confirm/resume/" in _resume_url(response)
    from community import setup_views

    monkeypatch.setattr(
        setup_views, "_feature_changes", lambda request, keys: {key: not features.enabled(key)}
    )
    response = client.post(
        reverse("setup_step", args=["features"]), {"action": "save", "confirm": "yes"}
    )
    assert "/confirm/resume/" in _resume_url(response)


def test_every_service_with_a_rules_own_window_names_it_in_its_refusal():
    """SIR-1504: a refusal without the window never led to the check."""
    import inspect

    from accounts import new_methods, recovery_shorten
    from core import backup_schedule, delayed

    for module in (new_methods, recovery_shorten, backup_schedule, delayed, security_level):
        source = inspect.getsource(module)
        assert source.count("fresh_mfa.refusal(") == source.count("seconds=seconds") + source.count(
            "seconds=approval_rules.fresh_seconds(RULE),\n"
        ) + source.count("seconds=approval_rules.fresh_seconds(LOWER_RULE),\n"), module.__name__


# --- A second person's step one person may complete alone (part 26) ------------------------


@pytest.fixture
def setup_on():
    from core import setup_mode

    setup_mode.start(reason="fresh install")


def _letter(writer):
    from documents import board_letters as bl
    from documents.tests.test_board_letters import write

    letter = write(writer, [writer])
    return letter, reverse("board_letter", args=[letter.pk]), bl


def _agree(client, letter, page, **extra):
    return client.post(
        reverse("board_letter_action", args=[letter.pk]),
        {"action": "agree", "version": "1"},
        HTTP_REFERER="http://testserver" + page,
        **extra,
    )


def test_agreeing_ones_own_letter_in_setup_mode_asks_for_the_check_and_finishes(
    client, board, setup_on
):
    """Owner 2026-12-23: "confirm it's you first, then try again" with no way to do it."""
    make_member(board=True)
    letter, page, bl = _letter(board)
    _sign_in(client, board, age=3600)
    url = _resume_url(_agree(client, letter, page))
    assert not bl.state(letter).agreed
    _pass_check(client)
    html = client.get(url).content.decode()
    assert "then try again" not in html  # the check was asked instead
    done = _resubmit(client, html)
    assert done.status_code == 302 and done["Location"] == page
    assert bl.state(letter).agreed
    assert "Wording agreed" in client.get(page).content.decode()


def test_a_second_persons_step_is_refused_as_before_when_nobody_may_act_alone(client, board):
    # Where the board asks for another board member (at first the writer may: D-ASK).
    ar._record("board_letters.agree", ar.APPROVERS, ar.OTHER, actor=None, how="t")
    ar.forget()
    make_member(board=True)
    letter, page, bl = _letter(board)
    _sign_in(client, board, age=3600)
    response = _agree(client, letter, page)
    assert response.status_code == 302 and response["Location"] == page
    shown = client.get(page).content.decode()
    assert "Another board member agrees the wording you wrote." in shown
    assert "then try again" not in shown and not bl.state(letter).agreed


def test_a_step_a_script_sent_keeps_its_answer(client, board, setup_on):
    make_member(board=True)
    letter, page, bl = _letter(board)
    _sign_in(client, board, age=3600)
    for header in ({"HTTP_HX_REQUEST": "true"}, {"HTTP_SEC_FETCH_MODE": "cors"}):
        assert _agree(client, letter, page, **header)["Location"] == page
    assert not bl.state(letter).agreed and fresh_resume.SESSION_KEY not in client.session


def _refused(rf, user, *, level=None, body="", status=200):
    """A POST a service refused with an offer, answered with ``body``."""
    from django.contrib.messages.storage.fallback import FallbackStorage
    from django.http import HttpResponse

    request = rf.post("/letters/", {"a": "1"})
    request.user, request.session = user, Client().session
    request._messages = FallbackStorage(request)
    words = fresh_resume.offer("Confirm it's you first, then try again.", request=request)
    if level is not None:
        request._messages.add(level, "Saved.")
    page = HttpResponse(body.replace("WORDS", words), status=status)
    return fresh_resume.after_refusal(request, page)


def test_the_check_is_asked_only_when_the_offer_is_what_the_page_shows(rf, board):
    from django.contrib import messages

    for status in (200, 400, 403):
        shown = _refused(rf, board, body="<p>Another must. WORDS</p>", status=status)
        assert shown.status_code == 302 and "next=" in shown["Location"]
    escaped = "Confirm it&#x27;s you first, then try again."  # as a template writes it
    assert _refused(rf, board, body=escaped).status_code == 302
    # Refused for another reason, or the submission did something: never sent again.
    assert _refused(rf, board, body="<p>Choose a date.</p>").status_code == 200
    assert _refused(rf, board, body="WORDS", level=messages.SUCCESS).status_code == 200


def test_the_words_are_never_told_to_someone_they_cannot_help(rf, board, setup_on):
    """The manager, or a board member who did not reopen setup mode."""
    from core import setup_mode, sole_board

    make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    for user, told in ((board, True), (manager, False)):
        request = rf.post("/")
        request.user, request.session = user, {}
        with sole_board.serving(request):
            words = setup_mode.refusal("Another board member decides.")
        assert ("you can complete this alone" in words) is told


def test_the_sole_board_member_is_led_to_the_check(client, board, rf, monkeypatch):
    """The banner links to it, and a refused step on their own home's matter asks for it."""
    from core import conflicts, sole_board

    def banner():
        page = client.get(reverse("sole_board")).content.decode()
        return page.split("data-sole-board-banner", 1)[1].split("</div>", 1)[0]

    _sign_in(client, board, age=3600)
    assert "to complete a step alone" in banner()
    link = unescape(re.search(r'href="([^"]*confirm=[^"]*)"', banner())[1])
    asked = client.get(link)
    assert "reauthenticate" in asked["Location"] and "next=" in asked["Location"]
    away = client.get(reverse("sole_board"), {"confirm": "https://example.com/x"})
    assert "example.com" not in away["Location"]
    _pass_check(client)
    assert "to complete a step alone" not in banner()

    request = rf.post("/")
    request.user, request.session = board, {}
    monkeypatch.setattr(conflicts, "is_own", lambda *a, **k: True)
    with pytest.raises(conflicts.OwnMatterError), sole_board.serving(request):
        conflicts.refuse(board, board, area="test", request=request)
    offers = getattr(request, fresh_resume._OFFERED_ATTR)
    assert offers == [(sole_board.fresh_needed_words(), None)]
    monkeypatch.undo()
    _sign_in(client, board, age=3600)
    check = client.get(reverse("mfa_reauthenticate")).content.decode()
    assert "data-sole-board-banner" in check and "to complete a step alone" not in check


def test_a_refusal_page_and_words_only_shown_are_told_apart(rf, board):
    """A "no access" page answering an offered step asks for the check; words
    drawn beside the buttons of a page that says something else do not."""
    from django.contrib.messages.storage.fallback import FallbackStorage
    from django.http import HttpResponse

    words = "Confirm it's you first, then try again."

    def request():
        request = rf.post("/letters/", {"a": "1"})
        request.user, request.session = board, Client().session
        request._messages = FallbackStorage(request)
        return request

    for denied, asked in ((False, 403), (True, 302)):
        sent = request()
        fresh_resume.offer(words, request=sent, denied=denied)
        page = HttpResponse("No access.", status=403)
        assert fresh_resume.after_refusal(sent, page).status_code == asked

    sent = request()
    with fresh_resume.shown_only(sent):
        fresh_resume.offer(words, request=sent)
    page = HttpResponse(f"Give a reason. {words}")
    assert fresh_resume.after_refusal(sent, page).status_code == 200


@pytest.mark.parametrize(
    ("data", "why", "says"),
    [
        ({"discard": "1", "run_key": "r1"}, "", ""),
        ({"note": "x", "api_key": "k"}, "secret", "Enter the key again"),
        ({"note": "x", "file": "upload"}, "file", "choose the file"),
        ({"note": "x" * 70_000}, "long", "too long to keep"),
    ],
)
def test_the_note_after_the_check_says_what_to_do_again(rf, board, data, why, says):
    from django.core.files.uploadedfile import SimpleUploadedFile

    if data.get("file"):
        data = data | {"file": SimpleUploadedFile("a.pdf", b"%PDF-1.4")}
    request = rf.post("/", data)
    request.user, request.session = board, {}
    record = fresh_resume.keep(request, "/")
    assert record["why"] == why and record["stripped"] is bool(why)
    if why:
        assert says in fresh_resume.reenter_note(record)
    else:
        assert dict(record["fields"]) == {"discard": ["1"], "run_key": ["r1"]}


def test_a_rule_set_to_one_board_member_offers_the_check_to_the_request_being_served(
    rf, board, monkeypatch
):
    """Many services word the refusal without passing their request on."""
    from core import approval_rules, sole_board

    monkeypatch.setattr(approval_rules, "starter_may_approve", lambda *a, **k: True)
    monkeypatch.setattr(approval_rules, "notice_waiting", lambda *a, **k: False)
    monkeypatch.setattr(approval_rules, "fresh_on", lambda *a, **k: True)
    request = rf.post("/")
    request.user, request.session = board, {}
    with sole_board.serving(request):
        words = approval_rules.refusal("ledger.writeoff", "Another board member approves it.")
    assert "confirm it's you" in words
    assert getattr(request, fresh_resume._OFFERED_ATTR)[0][0] == words
