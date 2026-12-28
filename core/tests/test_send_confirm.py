"""One question before a formal communication goes out, in the portal's own box, and
no browser boxes (D-ASK, owner 2026-12-25)."""

from __future__ import annotations

import re
import subprocess  # nosec B404 - runs node on the repository's own test script
from pathlib import Path

import pytest
from django.http import HttpResponse
from django.template import Context, Template
from django.test import RequestFactory
from django.urls import get_resolver, reverse

from comms.models import Announcement
from comms.tests.test_announcement_preview import FORM
from community.tests.factories import make_member
from core import send_confirm
from governance.tests.test_live_poll_js import LIMIT, NODE, _node_has_playwright

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "templates"
# Every page that sends something formal, or something to several homes: its form
# asks first. Inbox and message replies are not here (the owner: "This doesn't apply
# to the inbox function").
FORMAL = {
    "accounts/rollout/letters_held.html": 1,
    "accounts/rollout/page.html": 4,
    "accounts/rollout/send.html": 1,
    "comms/_paper_service.html": 3,
    "comms/announcement_detail.html": 1,
    "comms/announcements.html": 1,
    "comms/mail_hold_confirm.html": 1,
    "comms/owner_communication.html": 1,
    "comms/partials/send_document.html": 2,
    "comms/urgent_notice.html": 1,
    "compliance/detail.html": 1,
    "core/bulk_confirm.html": 1,
    "documents/letters/_ways_to_mail.html": 1,
    "documents/letters/detail.html": 1,
    "governance/amendment_ballot.html": 1,
    "governance/election_detail.html": 1,
    "governance/live/minutes.html": 2,
    "governance/meeting/_minutes_draft.html": 1,
    "governance/presidents_letter_sign.html": 1,
    "governance/social_announce.html": 1,
    "governance/survey_detail.html": 1,
    "governance/vote_detail.html": 1,
    "ledger/collection_detail.html": 1,
    "ledger/collections.html": 4,
    "ledger/opening_statements.html": 2,
    "ledger/statement_send.html": 1,
    "partials/workflow.html": 1,
}


def test_every_formal_send_asks_and_the_inbox_does_not():
    found = {
        str(p.relative_to(TEMPLATES)): p.read_text().count("{% confirm_send ")
        for p in TEMPLATES.rglob("*.html")
    }
    assert {k: n for k, n in found.items() if n} == FORMAL
    assert not [k for k in FORMAL if "inbox" in k or "thread" in k]


def test_no_script_opens_a_browser_box_of_its_own():
    """Only the fallbacks, for a browser without the portal's box."""
    calls = {}
    for path in (ROOT / "static/js").glob("*.js"):
        n = len(re.findall(r"window\.(?:alert|confirm|prompt)\(", path.read_text()))
        n += len(re.findall(r"(?<![\w.])(?:alert|confirm|prompt)\(", path.read_text()))
        if n:
            calls[path.name] = n
    assert calls == {"app.js": 2, "ask.js": 3}


def test_the_words_of_a_question(monkeypatch):
    q = send_confirm.question(
        title="Send {}?", of="the notice", homes=44, email=38, letters=6, cents=750, service="X"
    )
    assert (q["title"], q["to"]) == ("Send the notice?", "44 homes")
    assert q["how"] == "38 by email, 6 by printed mail"
    assert q["cost"] == "About $7.50 through X" and q["yes"] == "Send to 44 homes"
    assert q["word"] == "SEND"
    one = send_confirm.question("a text", homes=1, unit="person/people")
    assert (one["title"], one["to"], one["cost"]) == ("Send a text?", "1 person", "")
    assert send_confirm.question("it", formal=False)["word"] == ""
    said = send_confirm.question(says="Uphold the notice? The owners are emailed.", yes="Uphold")
    assert (said["title"], said["note"]) == ("Uphold the notice?", "The owners are emailed.")
    monkeypatch.setattr(send_confirm, "TYPE_THE_WORD", "never")
    assert send_confirm.question("it")["word"] == ""
    monkeypatch.setattr(send_confirm, "TYPE_THE_WORD", "always")
    assert send_confirm.question("it", formal=False)["word"] == "SEND"


def test_the_words_are_escaped():
    out = Template("{% load portal %}{% confirm_send title=t %}").render(
        Context({"t": '"><script>x</script>'})
    )
    assert "<script>" not in out and out.count("<input") == 1


def _asked(data, on="", unless=""):
    signed = re.search(
        r'value="([^"]+)"', send_confirm.field(send_confirm.question("it"), on, unless)
    )[1]
    request = RequestFactory().post("/x/", {"send_check": signed, **data})
    return send_confirm._asked(request)


def test_on_and_unless_decide_whether_it_asks():
    assert _asked({})["title"] == "Send it?"
    assert _asked({"action": "comment"}, on="action=send") is None
    assert _asked({"action": "send"}, on="action=send|action=publish")
    assert _asked({"step": "preview"}, unless="step=preview|also_mail") is None
    assert _asked({"also_mail": "on"}, unless="step=preview|also_mail") is None
    assert _asked({"also_mail": ""}, unless="step=preview|also_mail")
    assert _asked({"send_check": "yes"}) is None
    assert _asked({"send_check": "changed"})["word"] == "SEND"


@pytest.mark.django_db
def test_without_the_script_the_server_asks_before_it_publishes(client):
    client.force_login(make_member(board=True))
    url = reverse("announcements")
    page = client.get(url).content.decode()
    signed = re.search(r'name="send_check" value="([^"]+)"', page)[1]
    data = {k: v for k, v in FORM.items() if k != "also_mail"} | {"send_check": signed}
    asked = client.post(url, data).content.decode()
    assert 'data-testid="send-confirm-page"' in asked and "Nothing has been sent yet." in asked
    assert FORM["title"] in asked  # what was typed is kept
    wrong = client.post(url, data | {"send_asked": "1", "send_word": "sen"}).content.decode()
    assert "Type SEND to send it." in wrong
    assert not Announcement.objects.exists()
    client.post(url, data | {"send_asked": "1", "send_word": " send "})
    assert Announcement.objects.count() == 1


@pytest.mark.django_db
def test_the_question_gives_nobody_a_permission(client):
    client.force_login(make_member())
    answer = client.post(reverse("announcements"), FORM | {"send_check": "yes"})
    assert answer.status_code == 403 and not Announcement.objects.exists()


def test_a_signed_out_or_other_kind_of_post_is_left_alone(rf):
    ask = send_confirm.SendConfirmMiddleware(lambda r: HttpResponse())
    json = rf.post("/x/", data="{}", content_type="application/json")
    assert ask.process_view(json, None, (), {}) is None
    assert ask.process_view(rf.post("/x/", {"send_check": "x"}), None, (), {}) is None


def _exempt(resolver):
    for p in resolver.url_patterns:
        if hasattr(p, "url_patterns"):
            yield from _exempt(p)
        elif getattr(p.callback, "csrf_exempt", False) and p.name:
            yield p.name


def test_no_formal_send_goes_to_a_view_the_server_passes_over():
    """A view that sets its upload limit before reading the body is passed over."""
    exempt = set(_exempt(get_resolver()))
    assert "amendment_recorded" in exempt
    for name in FORMAL:
        for form in re.findall(r"<form\b.*?</form>", (TEMPLATES / name).read_text(), re.S):
            if "confirm_send" in form:
                assert not exempt & set(re.findall(r"{% url '(\w+)'", form)), name


@pytest.mark.skipif(not _node_has_playwright(), reason="Playwright is not installed for node")
def test_the_box_in_a_real_browser():
    run = subprocess.run(  # noqa: S603  # nosec B603
        [NODE, str(ROOT / "core/tests/js/ask_browser.js")],
        capture_output=True,
        text=True,
        timeout=LIMIT,
        check=False,
        cwd=ROOT,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.strip() == "ok"


@pytest.mark.django_db
def test_minutes_opened_before_anothers_approval_never_publish_unasked():
    """The page said more approvals are needed; meanwhile this one became the last."""
    from community.tests.factories import LotFactory
    from governance.models import LiveMinutes
    from governance.tests import test_live_meeting_090 as live

    board = [make_member(board=True, lots=[LotFactory()]) for _ in range(3)]
    m, c = live._running({"board": board})
    live._post(c[0], m, "end_review")
    review = reverse("live_minutes", args=[m.pk])
    c[0].post(review, {"action": "send", "mode": "now"})
    minutes = LiveMinutes.objects.get(meeting=m)
    assert 'name="waits" value="1"' in c[2].get(review).content.decode()
    approve = {"action": "approve", "sha": minutes.sha256, "waits": "1"}
    c[1].post(review, approve)
    page = c[2].post(review, approve, follow=True).content.decode()
    assert "yours publishes the minutes" in page and "data-send-check" in page
    minutes.refresh_from_db()
    assert not minutes.published_at
    c[2].post(review, {"action": "approve", "sha": minutes.sha256})
    minutes.refresh_from_db()
    assert minutes.published_at
