"""Area walk (B084): communications and the association inbox, as every persona.

The association inbox (0.70.0 to 0.77.0): who reads which tab; replies read
from a fake IMAP mailbox by the real reader and landing on their thread;
held mail and "Confirm and add to the thread"; one board voice in pages and
emails; new items, filing, blocking and junk; saving an address; settings
and the purge; the speed features (claim, snooze, reminders, rules, saved
replies, the daily email); type-ahead and the phishing warning; the first
connection (D171). Threads with several people and Anonymous mode (0.73.0).
Paper mail through a print-and-mail service on the worker, in part when one
address cannot be read, through Click2Mail; letters with their enclosures;
the "Prefer to get these by email?" box and /email. The previous owners'
notice in Transfer to new owner. The pre-launch message hold (D173) and one
owner by email (D174) where these features send.

Everything goes through the persona community (personas.py): real sign-in,
the pages through the test client; services are called directly only to set
a scenario up or where no page exists (each such call says so). Outside
services are fakes (IMAP, PostGrid, Click2Mail), so nothing reaches the
network. Fictional data only.

Every persona is decided for every function this file adds in matrix.py
(``who`` and ``DECISIONS``); test_catalogue_guard.py checks it.
"""

from __future__ import annotations

import datetime
import io
import json

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import matrix, variants
from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These scenarios walk the two-person path of "keys.service_change"; the owner's
    starting values (D181 addendum) are walked in
    core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "keys.service_change")


DOMAIN = "oakcreek-persona.example"
REPLY = f"board@{DOMAIN}"
AUTHSERV = "mx.persona-mail.example"
OUTSIDE = "casey.fencer@builder.example"  # a fictional contractor
STRANGER = "stranger@else.example"
OK_AUTH = (
    f"{AUTHSERV}; spf=pass smtp.mailfrom={{d}}; dkim=pass header.d={{d}}; "
    "dmarc=pass header.from={d}"
)
TOWN = "Anytown, PA 19380"
FORWARD = "5 New Place\nExampletown, PA 19001"
POSTGRID_TEST_KEY = "test_sk_" + "P3rs0n4K3yAbCdEf"  # fictional
POSTGRID_LIVE_KEY = "live_sk_" + "P3rs0n4L1v3AbCdE"  # fictional

WITH_MFA = tuple(k for k in P.LOGINS if k != "unenrolled")
STAFF_SIDE = (*P.BOARD, "manager")  # inbox.act and thread recipients
INBOX_READERS = (*STAFF_SIDE, "auditor")


def walked(function: str) -> tuple[str, ...]:
    return matrix.BY_KEY[function].who


def others(function: str, *allowed: str) -> list[str]:
    """The walked personas of ``function`` that are not ``allowed``."""
    return [k for k in walked(function) if k not in allowed]


# --- Shared set-up ------------------------------------------------------------------------------


def _sys(reason="persona comms inbox"):
    from core.scoping import system_access

    return system_access(reason)


@pytest.fixture
def inbox_on(world, settings, monkeypatch):
    """The association inbox on with its server settings (a fictional
    mailbox and the provider's authserv-id), two topic addresses, and one
    fake IMAP mailbox for the scenario (the reader remembers what it read)."""
    from comms.models import InboxTopicAddress, InboxTopicKind
    from comms.tests.fake_imap import FakeMailbox
    from core import credential_checks, credentials, features
    from core.policy import SYSTEM

    monkeypatch.setattr(credential_checks, "resolve", lambda host: ["93.184.215.14"])
    settings.INBOX_IMAP_HOST = "imap.persona-mail.example"
    settings.INBOX_IMAP_PORT = 993
    settings.INBOX_IMAP_USER = REPLY
    settings.INBOX_IMAP_PASSWORD = "fictional-password"  # nosec B105 - fictional
    settings.INBOX_IMAP_FOLDER = "INBOX"
    settings.INBOX_REPLY_ADDRESS = REPLY
    settings.INBOX_AUTHSERV_ID = AUTHSERV
    credentials.forget()
    features.set_feature("inbox", True, actor=SYSTEM)
    with _sys():
        arc = InboxTopicAddress.objects.create(
            local_part="arc", kind=InboxTopicKind.ARC, arc_reviewers_see=True
        )
        finance = InboxTopicAddress.objects.create(
            local_part="finance", kind=InboxTopicKind.FINANCE
        )
    box = FakeMailbox()
    _BOX["box"] = box
    yield {"arc": arc, "finance": finance, "box": box}
    _BOX.clear()


_BOX: dict = {}
_N = iter(range(1, 10**6))


def raw(
    *,
    sender: str,
    to: str = REPLY,
    subject: str = "Re: your request",
    body: str = "Thanks, it is still broken.",
    auth: str = "ok",
    name: str = "A Persona",
    headers: str = "",
) -> bytes:
    """One fictional inbound email as the provider hands it over, with a
    fixed date (no wall clock)."""
    domain = sender.rpartition("@")[2]
    lines = []
    if auth == "ok":
        lines.append(f"Authentication-Results: {OK_AUTH.format(d=domain)}")
    elif auth == "fail":
        lines.append(
            f"Authentication-Results: {AUTHSERV}; spf=fail smtp.mailfrom={domain}; "
            f"dkim=none; dmarc=fail header.from={domain}"
        )
    n = next(_N)
    lines += [
        f"Received: from {domain} by {AUTHSERV}; Thu, 03 Dec 2026 10:00:01 -0500",
        f"Delivered-To: {to}",
        f"From: {name} <{sender}>",
        f"To: {to}",
        f"Subject: {subject}",
        "Date: Thu, 03 Dec 2026 10:00:00 -0500",
        f"Message-ID: <persona{n}@{domain}>",
    ]
    if headers:
        lines += headers.strip().split("\n")
    lines += ["MIME-Version: 1.0", "Content-Type: text/plain; charset=utf-8", ""]
    return ("\r\n".join(lines) + "\r\n" + body).encode()


def read_mailbox(*messages: bytes) -> dict:
    """Deliver ``messages`` to the scenario's fake mailbox and run the real
    reader (the worker's two-minute task; no page)."""
    from comms import inbox_reader

    box = _BOX["box"]
    for message in messages:
        box.deliver(message)
    result = inbox_reader.poll(factory=box.factory())
    assert result["state"] == "ok", result
    assert not box.deleted_anything()
    return result


def latest_email():
    from comms.models import InboundEmail

    with _sys():
        return InboundEmail.objects.latest("pk")


def email_count() -> int:
    from comms.models import InboundEmail

    with _sys():
        return InboundEmail.objects.count()


def other_mail(subject="Cheap pills (persona)", sender=STRANGER, **kw):
    """An email from an unknown sender, read by the reader: Other email."""
    read_mailbox(raw(sender=sender, subject=subject, **kw))
    return latest_email()


def request_for(world, who: str, subject: str = "Gate squeaks (persona)", *, shared=False):
    """Set-up: an owner's request through the service the request page calls
    (``shared``: "Share with my household" ticked, D184)."""
    from operations import services as ops

    return ops.submit_request(
        lot=world[who].lot,
        request_type="maintenance",
        subject=subject,
        description="The gate by the pond squeaks.",
        share_with_household=shared,
        actor=world.user(who),
    )


def code_for(world, who: str, req) -> str:
    """Set-up: the reply code the portal puts on this person's thread emails."""
    from comms import inbox

    return inbox.issue_reply_code(world[who].person, "request", req.pk)


def reply_address(world, who: str, req) -> str:
    return f"board+{code_for(world, who, req)}@{DOMAIN}"


def messages_on(req):
    from comms.models import ThreadMessage

    with _sys():
        return list(ThreadMessage.objects.filter(subject_kind="request", subject_id=req.pk))


def inbox_actions(email=None):
    from comms.models import InboxAction

    with _sys():
        rows = InboxAction.objects.all()
        return list(rows.filter(email=email) if email is not None else rows)


def state_of(email):
    from comms import inbox

    return inbox.current_state(email)


def page(client, url, data=None) -> str:
    response = client.get(url, data or {})
    assert response.status_code == 200, (url, response.status_code)
    return response.content.decode()


def all_text(message) -> str:
    """Every header, the text body and the HTML part of one sent email."""
    msg = message.message()
    html = "".join(a[0] for a in getattr(message, "alternatives", []) or [])
    return "\n".join(f"{k}: {v}" for k, v in msg.items()) + "\n" + message.body + html


def pdf_pages(data: bytes) -> list[str]:
    from pypdf import PdfReader

    return [" ".join((p.extract_text() or "").split()) for p in PdfReader(io.BytesIO(data)).pages]


def to_sign_in(response) -> bool:
    return response.status_code == 302 and response["Location"].startswith(reverse("account_login"))


def link(url: str) -> str:
    from django.conf import settings

    return settings.PORTAL_BASE_URL + url


def street(lot) -> str:
    """A home's address as it is in the database now (never the shared
    world object, which another scenario's set-up must not change)."""
    from community.models import Lot

    with _sys():
        return Lot.objects.get(pk=lot.pk).street_address


# --- inbox.access ------------------------------------------------------------------------------


@pytest.fixture
def three_mails(world, inbox_on):
    """arc@ and finance@ from known owners (topic tabs hold known senders),
    and Other email from a stranger."""
    from comms.models import InboundEmail

    read_mailbox(
        raw(sender=world["joint_a"].email, to=f"arc@{DOMAIN}", subject="Deck plans (persona)"),
        raw(sender=world["two_lots"].email, to=f"finance@{DOMAIN}", subject="Payoff (persona)"),
        raw(sender=STRANGER, subject="Cheap pills (persona)"),
    )
    with _sys():
        return {
            "arc": InboundEmail.objects.get(subject="Deck plans (persona)"),
            "finance": InboundEmail.objects.get(subject="Payoff (persona)"),
            "other": InboundEmail.objects.get(subject="Cheap pills (persona)"),
        }


@pytest.mark.scenario("inbox.access")
@pytest.mark.parametrize("who", INBOX_READERS)
def test_board_manager_and_auditor_read_every_inbox_tab_and_email(world, as_, three_mails, who):
    client = as_(who)
    html = page(client, reverse("inbox"))
    for label in ("arc@", "finance@", "Held replies", "Not yet sorted", "Filed"):
        assert label in html, label
    assert "Deck plans (persona)" in html  # Needs reply holds every waiting email
    assert "Cheap pills (persona)" in page(client, reverse("inbox"), {"view": "unsorted"})
    for email in three_mails.values():
        assert email.subject in page(client, reverse("inbox_email", args=[email.pk]))
    assert f'href="{reverse("inbox")}"' in page(client, reverse("home"))
    assert inbox_actions() == []  # reading records nothing


@pytest.mark.scenario("inbox.access")
@pytest.mark.parametrize("who", INBOX_READERS)
def test_inbox_views_090_each_reader_sees_the_views_and_what_waits(
    world, as_, effects, three_mails, who
):
    """D200 (0.90.0): one row of views and More, Unknown senders with "Match
    to a person or home" for those who sort, an old address redirected, and
    the menu's count the Needs reply number (none for the auditor)."""
    from comms import inbox_list
    from core import my_items

    effects.mark()
    client = as_(who)
    html = page(client, reverse("inbox"))
    assert inbox_list.INTRO in html
    for key in (
        "needs",
        "mine",
        "owners",
        "vendors",
        "unknown",
        "held",
        "unsorted",
        "filed",
        "junk",
        "all",
        "t-arc",
        "t-finance",
    ):
        assert f'data-testid="inbox-view-{key}"' in html, key
    unknown = page(client, reverse("inbox"), {"view": "unknown"})
    assert "Cheap pills (persona)" in unknown and "Deck plans (persona)" not in unknown
    match = f'data-testid="match-{three_mails["other"].pk}"'
    assert (match in unknown) == (who != "auditor")
    response = client.get(reverse("inbox"), {"tab": "other"})
    assert response.status_code == 302 and response["Location"].endswith("?view=unsorted")
    user = world.user(who)
    count = my_items.nav_counts(user).get("inbox", 0)
    assert count == (0 if who == "auditor" else inbox_list.counts(user)["needs"])
    assert effects.nothing_changed(), effects.changes()
    # The sort they chose last opens every view for them, and only them (D-INBOX-SORT).
    chosen = {"view": "unknown", "sort": "newest", "sort_was": "oldest"}
    assert client.get(reverse("inbox"), chosen)["Location"].endswith("?view=unknown")
    newest = '<option value="newest" selected>'
    assert newest in page(client, reverse("inbox"), {"view": "needs"})
    other = "manager" if who != "manager" else "president"
    assert newest not in page(as_(other), reverse("inbox"), {"view": "needs"})


@pytest.mark.scenario("inbox.access", persona="auditor")
def test_the_auditor_reads_an_email_without_any_action_buttons(world, as_, three_mails):
    html = page(as_("auditor"), reverse("inbox_email", args=[three_mails["other"].pk]))
    assert 'data-testid="inbox-actions"' not in html
    html = page(as_("president"), reverse("inbox_email", args=[three_mails["other"].pk]))
    assert 'data-testid="inbox-actions"' in html


@pytest.mark.scenario("inbox.access", persona="arc_reviewer")
def test_the_arc_reviewer_reads_the_arc_tab_and_gets_404_elsewhere(
    world, as_, effects, three_mails
):
    effects.mark()
    client = as_("arc_reviewer")
    html = page(client, reverse("inbox"))
    assert "Deck plans (persona)" in html
    for hidden in ("finance@", "Not yet sorted", "Held replies", "Payoff", "Cheap pills"):
        assert hidden not in html, hidden
    for view in ("t-finance", "unsorted", "held", "filed", "junk", "all"):
        assert client.get(reverse("inbox"), {"view": view}).status_code == 404, view
    assert page(client, reverse("inbox_email", args=[three_mails["arc"].pk]))
    for key in ("finance", "other"):
        assert client.get(reverse("inbox_email", args=[three_mails[key].pk])).status_code == 404
    url = reverse("person_communication", args=[world["sole_owner"].person.pk])
    assert client.get(url).status_code == 403
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("inbox.access")
@pytest.mark.parametrize("who", others("inbox.access", *INBOX_READERS, "arc_reviewer", "anonymous"))
def test_everyone_else_is_refused_every_inbox_page_with_403(world, as_, three_mails, who):
    client = as_(who)
    assert client.get(reverse("inbox")).status_code == 403
    for email in three_mails.values():
        response = client.get(reverse("inbox_email", args=[email.pk]))
        assert response.status_code == 403
        assert email.subject not in response.content.decode()
    url = reverse("person_communication", args=[world["sole_owner"].person.pk])
    assert client.get(url).status_code == 403
    assert f'href="{reverse("inbox")}"' not in client.get(reverse("home")).content.decode()
    assert inbox_actions() == []


@pytest.mark.scenario("inbox.access", persona="anonymous")
def test_nobody_signed_in_is_sent_to_sign_in_from_every_inbox_page(world, as_, three_mails):
    client = as_("anonymous")
    for url in (
        reverse("inbox"),
        reverse("inbox_email", args=[three_mails["other"].pk]),
        reverse("person_communication", args=[world["sole_owner"].person.pk]),
    ):
        response = client.get(url)
        assert to_sign_in(response), url
        assert b"Cheap pills" not in response.content


@pytest.mark.scenario("inbox.access")
@pytest.mark.parametrize("who", ("president", "manager", "auditor", "arc_reviewer"))
def test_with_the_inbox_switched_off_every_inbox_page_is_404(world, as_, effects, three_mails, who):
    from core import features
    from core.policy import SYSTEM

    features.set_feature("inbox", False, actor=SYSTEM)
    effects.mark()
    client = as_(who)
    # D179: the Inbox list is also the board's list of owner questions, so it
    # stays open for the board and the manager (no email folders); every
    # email page is 404 for everyone.
    response = client.get(reverse("inbox"))
    if who in ("president", "manager"):
        assert response.status_code == 200
        assert 'data-testid="inbox-tabs"' not in response.content.decode()
    else:
        assert response.status_code == 404
    assert client.get(reverse("inbox_email", args=[three_mails["arc"].pk])).status_code == 404
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("inbox.access")
@pytest.mark.parametrize("who", INBOX_READERS)
def test_a_persons_communication_tab_shows_their_mail_only(world, as_, inbox_on, who):
    read_mailbox(
        raw(sender=world["sole_owner"].email, subject="About my fence (persona)"),
        raw(sender=world["two_lots"].email, subject="Someone else (persona)"),
    )
    url = reverse("person_communication", args=[world["sole_owner"].person.pk])
    html = page(as_(who), url)
    assert "About my fence (persona)" in html and "Someone else (persona)" not in html


# --- inbox.receive_reply -----------------------------------------------------------------------

OWNER_REPLIERS = (
    "arc_reviewer",
    "committee_chair",
    "committee_member",
    "other_committee",
    "sole_owner",
    "joint_a",
    "joint_b",
    "mixed_sole",
    "mixed_joint",
    "two_lots",
    "phone_only",
    "paper_owner",
    "autopay_owner",
    "credit_owner",
    "arrears_owner",
    "buyer",
)


@pytest.mark.scenario("inbox.receive_reply")
@pytest.mark.parametrize("who", OWNER_REPLIERS)
def test_an_owners_checked_emailed_reply_lands_on_their_own_request(
    world, as_, effects, inbox_on, who
):
    """The reply code, the owner's known address and the provider's check
    agree: the reader puts it on the thread in the owner's name; the owner
    sees "Sent by email", the board also "Email checked" and the address; the
    board is told without the text; the audit has flags, no address."""
    from comms.models import InboxActionKind, InboxState

    req = request_for(world, who)
    effects.mark()
    result = read_mailbox(
        raw(
            sender=world[who].email,
            to=reply_address(world, who, req),
            body="Squeaks Squeakmarkerword.",
        )
    )
    assert (result["read"], result["imported"], result["landed"]) == (1, 1, 1), result
    email = latest_email()
    assert state_of(email) == InboxState.ON_THREAD and email.auth == "checked"
    (message,) = messages_on(req)
    assert (message.author_id, message.internal, message.added_by_id) == (
        world.user(who).pk,
        False,
        None,
    )
    assert message.inbound_email_id == email.pk and message.body == "Squeaks Squeakmarkerword."
    (action,) = inbox_actions(email)
    assert action.kind == InboxActionKind.ADD_TO_ITEM and action.thread_message_id == message.pk
    owner_page = page(as_(who), reverse("request_detail", args=[req.pk]))
    assert "Squeaks Squeakmarkerword." in owner_page and "Sent by email" in owner_page
    assert "Email checked" not in owner_page
    board_page = page(as_("secretary"), reverse("request_detail", args=[req.pk]))
    assert "Email checked" in board_page and world[who].email in board_page
    assert effects.emails, "the board side is told of the reply"
    assert all("Squeakmarkerword" not in all_text(m) for m in effects.emails)
    (event,) = effects.audit("inbox.add_to_thread")
    assert event.metadata["automatic"] is True
    assert world[who].email not in str(event.metadata) and "Squeakmarkerword" not in str(
        event.metadata
    )


@pytest.mark.scenario("inbox.receive_reply")
@pytest.mark.parametrize("who", P.BOARD)
def test_a_board_member_replying_by_email_on_their_own_request_writes_as_the_owner(
    world, as_, inbox_on, who
):
    """D65: on their own home's request a board member is on the owner side,
    so their emailed reply is their own words, not an internal note."""
    req = request_for(world, who)
    read_mailbox(
        raw(sender=world[who].email, to=reply_address(world, who, req), body="Mine Minemarkerword")
    )
    (message,) = messages_on(req)
    assert message.author_id == world.user(who).pk and message.internal is False


@pytest.mark.scenario("inbox.receive_reply")
@pytest.mark.parametrize("who", ("president", "director", "manager"))
def test_staff_answering_a_thread_email_by_email_post_a_reply_everyone_sees(
    world, as_, effects, inbox_on, who
):
    """D185 (0.86.0): "a reply is a reply and should be seen by all". The
    board or manager answering the thread email sent to them (checked, from
    their known address) posts a public reply as the board; the owner sees it
    without the writer's name and is told "The board has replied" without
    the text (until 0.85.0 it was an internal note)."""
    req = request_for(world, "sole_owner")
    effects.mark()
    result = read_mailbox(
        raw(
            sender=world[who].email,
            to=reply_address(world, who, req),
            body="Fixed today Fixedtodaymarker",
        )
    )
    assert result["landed"] == 1, result
    (message,) = messages_on(req)
    assert message.author_id == world.user(who).pk and message.internal is False
    assert message.as_board is True
    owner_page = page(as_("sole_owner"), reverse("request_detail", args=[req.pk]))
    assert "Fixed today Fixedtodaymarker" in owner_page
    assert world[who].person.display_name not in owner_page
    assert [m for m in effects.emailed("sole_owner") if "replied" in m.subject]
    assert all("Fixedtodaymarker" not in all_text(m) for m in effects.emails)


@pytest.mark.scenario("inbox.receive_reply", persona="sole_owner")
def test_an_owners_reply_the_provider_could_not_confirm_is_held_as_not_checked(
    world, as_, inbox_on
):
    from comms.models import InboxHold, InboxState

    req = request_for(world, "sole_owner")
    read_mailbox(
        raw(
            sender=world["sole_owner"].email,
            to=reply_address(world, "sole_owner", req),
            auth="fail",
        )
    )
    email = latest_email()
    assert (email.hold, email.auth, state_of(email)) == (
        InboxHold.NOT_CHECKED,
        "not_checked",
        InboxState.INBOX,
    )
    assert messages_on(req) == []
    held = page(as_("president"), reverse("inbox"), {"view": "held", "group": "0"})
    assert reverse("inbox_email", args=[email.pk]) in held and "Not checked" in held


@pytest.mark.scenario("inbox.receive_reply", persona="two_lots")
def test_another_owner_writing_with_this_owners_reply_code_is_held_as_unknown_sender(
    world, inbox_on
):
    from comms.models import InboxHold

    req = request_for(world, "sole_owner")
    read_mailbox(raw(sender=world["two_lots"].email, to=reply_address(world, "sole_owner", req)))
    assert latest_email().hold == InboxHold.UNKNOWN_SENDER
    assert messages_on(req) == []


@pytest.mark.scenario("inbox.receive_reply", persona="sole_owner")
def test_a_reply_code_nobody_was_issued_matches_nothing(world, inbox_on):
    from comms.models import InboxHold

    req = request_for(world, "sole_owner")
    read_mailbox(raw(sender=world["sole_owner"].email, to=f"board+abcdefghjkmn@{DOMAIN}"))
    assert latest_email().hold == InboxHold.NO_MATCH
    assert messages_on(req) == []


HELD_REPLIERS = {
    # persona: whose request (an owner with a login) or which home (raised for it)
    "tenant": "sole_owner",  # a tenant posts only on a request they raised
    "view_only": "joint_a",
    "former_owner": "buyer",  # the home they sold
    "sole_no_login": "@director",  # their shared home's request, raised by the director
    "paper_no_login": "sole_owner",  # no login: never writes on any thread
    "household_no_login": "two_lots",
}


@pytest.mark.scenario("inbox.receive_reply")
@pytest.mark.parametrize("who", tuple(HELD_REPLIERS))
def test_contacts_former_owners_and_people_without_a_login_never_post_by_email(
    world, inbox_on, who
):
    """Their reply is kept in the Inbox, held as "cannot post"; nothing lands."""
    from comms.models import InboxHold

    whose = HELD_REPLIERS[who]
    req = _shared_home_request(world) if whose == "@director" else request_for(world, whose)
    read_mailbox(
        raw(sender=world[who].person.email, to=reply_address(world, who, req), body="From me")
    )
    assert latest_email().hold == InboxHold.CANNOT_POST, who
    assert messages_on(req) == []


def _shared_home_request(world):
    """Set-up: the director's request for the home they share with the owner
    recorded as sole (the service the request page calls)."""
    from operations import services as ops

    return ops.submit_request(
        lot=world.lots["demo_join"],
        request_type="maintenance",
        subject="Shared roof (persona)",
        description="The roof leaks.",
        actor=world.user("director"),
    )


@pytest.mark.scenario("inbox.receive_reply", persona="authorized")
def test_an_authorized_contact_on_the_joint_home_posts_by_email_like_the_owners(world, inbox_on):
    """On a request joint_a shared with the household (D184)."""
    req = request_for(world, "joint_a", shared=True)
    read_mailbox(raw(sender=world["authorized"].email, to=reply_address(world, "authorized", req)))
    (message,) = messages_on(req)
    assert message.author_id == world.user("authorized").pk and not message.internal


@pytest.mark.scenario("inbox.receive_reply", persona="authorized")
def test_a_household_member_never_posts_by_email_on_a_private_request(world, inbox_on):
    """D184: joint_a's private request is not the household's thread."""
    from comms.models import InboxHold

    req = request_for(world, "joint_a")
    read_mailbox(raw(sender=world["authorized"].email, to=reply_address(world, "authorized", req)))
    assert latest_email().hold == InboxHold.CANNOT_POST
    assert messages_on(req) == []


@pytest.mark.scenario("inbox.receive_reply", persona="sole_owner")
def test_the_reader_imports_one_copy_and_skips_spam_and_mail_for_other_addresses(world, inbox_on):
    req = request_for(world, "sole_owner")
    same = raw(sender=world["sole_owner"].email, to=reply_address(world, "sole_owner", req))
    result = read_mailbox(
        same,
        same,
        raw(sender="spam@else.example", headers="X-Spam-Flag: YES"),
        raw(sender="someone@else.example", to=f"nobody@{DOMAIN}"),
    )
    assert (result["imported"], result["landed"]) == (1, 1), result
    assert email_count() == 1 and len(messages_on(req)) == 1
    # Both copies leave the inbox folder for "Portal imported"; nothing is deleted.
    assert len(inbox_on["box"].folders["Portal imported"]) == 2


# --- inbox.held_confirm ------------------------------------------------------------------------


@pytest.fixture
def held(world, inbox_on):
    """The sole owner's reply the provider could not confirm, held in the
    Inbox, on their request."""
    req = request_for(world, "sole_owner")
    read_mailbox(
        raw(
            sender=world["sole_owner"].email,
            to=reply_address(world, "sole_owner", req),
            auth="fail",
            body="Unconfirmed words Unconfirmedmarker",
        )
    )
    return {"req": req, "email": latest_email()}


def _confirm(client, held):
    return client.post(
        reverse("thread_email_confirm", args=["request", held["req"].pk, held["email"].pk])
    )


@pytest.mark.scenario("inbox.held_confirm")
@pytest.mark.parametrize("who", STAFF_SIDE)
def test_board_and_manager_confirm_a_not_checked_reply_onto_the_thread(
    world, as_, effects, held, who
):
    """Then "Sender not confirmed by the mail server · added by ..." on the
    board side only; the owner sees their words as sent by email."""
    from comms.models import InboxActionKind, InboxState

    response = _confirm(as_(who), held)
    assert response.status_code == 302
    assert response["Location"].endswith(
        reverse("request_detail", args=[held["req"].pk]) + "#thread"
    )
    assert state_of(held["email"]) == InboxState.ON_THREAD
    (message,) = messages_on(held["req"])
    assert (message.author_id, message.added_by_id, message.internal) == (
        world.user("sole_owner").pk,
        world.user(who).pk,
        False,
    )
    assert inbox_actions(held["email"])[-1].kind == InboxActionKind.CONFIRM_ADD
    mine = page(as_(who), reverse("request_detail", args=[held["req"].pk]))
    assert "Sender not confirmed by the mail server · added by you" in mine
    owner_page = page(as_("sole_owner"), reverse("request_detail", args=[held["req"].pk]))
    assert "Unconfirmed words Unconfirmedmarker" in owner_page and "Sent by email" in owner_page
    assert "not confirmed" not in owner_page
    assert world[who].person.display_name not in owner_page
    (event,) = effects.audit("inbox.add_to_thread")
    assert world["sole_owner"].email not in str(event.metadata)


@pytest.mark.scenario("inbox.held_confirm")
@pytest.mark.parametrize(
    "who", ("auditor", "arc_reviewer", "sysadmin", "sole_owner", "joint_a", "tenant", "two_lots")
)
def test_everyone_else_gets_404_confirming_a_held_reply_and_it_stays_held(
    world, as_, effects, held, who
):
    """The item is fetched through its scoping and the email through the
    Inbox's: the auditor and the ARC reviewer (no inbox.act on a request),
    the owner, other owners and contacts all get 404."""
    from comms.models import InboxState

    assert _confirm(as_(who), held).status_code == 404
    assert state_of(held["email"]) == InboxState.INBOX
    assert messages_on(held["req"]) == [] and inbox_actions(held["email"]) == []
    assert "Unconfirmed words Unconfirmedmarker" not in page(
        as_("sole_owner"), reverse("request_detail", args=[held["req"].pk])
    )


@pytest.mark.scenario("inbox.held_confirm")
@pytest.mark.parametrize("who", P.BOARD)
def test_a_board_member_never_confirms_a_held_reply_on_their_own_request(world, as_, inbox_on, who):
    """D65: their own home's request is another board member's to handle."""
    from comms.models import InboxState

    req = request_for(world, who)
    read_mailbox(raw(sender=world[who].email, to=reply_address(world, who, req), auth="fail"))
    email = latest_email()
    held_ = {"req": req, "email": email}
    response = _confirm(as_(who), held_)
    assert response.status_code in (302, 404)
    assert state_of(email) == InboxState.INBOX and messages_on(req) == []
    other = "secretary" if who != "secretary" else "president"
    assert _confirm(as_(other), held_).status_code == 302
    assert state_of(email) == InboxState.ON_THREAD


# --- D185 (0.86.0): a staff member's emailed reply -----------------------------------------


def _staff_reply(world, who, req, *, sender=None, auth="ok", body="Fixed Staffreplymarker"):
    """A thread email sent to ``who`` (a staff persona) answered by email."""
    from comms import inbox

    code = inbox.issue_reply_code(world[who].person, "request", req.pk)
    read_mailbox(
        raw(sender=sender or world[who].email, to=f"board+{code}@{DOMAIN}", auth=auth, body=body)
    )
    return latest_email()


@pytest.mark.scenario("inbox.held_confirm")
@pytest.mark.parametrize("who", STAFF_SIDE)
def test_a_staff_members_checked_emailed_reply_is_a_reply_everyone_sees(
    world, as_, effects, inbox_on, who
):
    from comms.models import InboxState

    req = request_for(world, "sole_owner")
    email = _staff_reply(world, who, req)
    assert state_of(email) == InboxState.ON_THREAD
    (message,) = messages_on(req)
    assert message.author_id == world.user(who).pk
    assert not message.internal and message.as_board
    owner_page = page(as_("sole_owner"), reverse("request_detail", args=[req.pk]))
    assert "Fixed Staffreplymarker" in owner_page
    assert world[who].person.display_name not in owner_page
    (event,) = effects.audit("inbox.staff_reply_posted")
    assert event.metadata["email_id"] == email.pk and "@" not in str(event.metadata)
    assert any(world["sole_owner"].email in m.to for m in effects.emails)


@pytest.mark.scenario("inbox.held_confirm")
@pytest.mark.parametrize("who", STAFF_SIDE)
def test_a_staff_reply_failing_a_check_waits_for_that_staff_member_alone(
    world, as_, effects, inbox_on, who
):
    from comms.models import InboxHold, InboxState
    from core.my_items import items_for

    req = request_for(world, "sole_owner")
    email = _staff_reply(world, who, req, auth="fail")
    assert email.hold == InboxHold.STAFF_CONFIRM and messages_on(req) == []
    (held_event,) = effects.audit("inbox.staff_reply_held")
    assert held_event.metadata["reason"] == "not_checked"
    url = reverse("inbox_staff_reply", args=[email.pk])
    assert any(i.url == url for i in items_for(world.user(who)))
    for other in [k for k in (*STAFF_SIDE, "auditor", "sole_owner") if k != who]:
        assert as_(other).post(url, {"do": "reply"}).status_code in (403, 404), other
    assert messages_on(req) == [] and state_of(email) == InboxState.INBOX
    assert as_(who).post(url, {"do": "reply"}).status_code == 302
    (message,) = messages_on(req)
    assert message.author_id == world.user(who).pk and not message.internal
    assert effects.audit("inbox.staff_reply_confirmed")


@pytest.mark.scenario("inbox.held_confirm", persona="treasurer")
def test_a_look_alike_address_never_posts_as_the_treasurer(world, effects, inbox_on):
    from comms.models import InboxHold

    req = request_for(world, "sole_owner")
    local, _, domain = world["treasurer"].email.partition("@")
    email = _staff_reply(world, "treasurer", req, sender=f"{local}@{domain}.co")
    assert email.hold == InboxHold.STAFF_CONFIRM and messages_on(req) == []
    assert effects.audit("inbox.staff_reply_held")[-1].metadata["reason"] == "unknown_sender"


@pytest.mark.scenario("inbox.held_confirm", persona="anonymous")
def test_nobody_signed_in_cannot_confirm_a_held_reply(world, as_, held):
    from comms.models import InboxState

    assert to_sign_in(_confirm(as_("anonymous"), held))
    assert state_of(held["email"]) == InboxState.INBOX


@pytest.mark.scenario("inbox.held_confirm", persona="treasurer")
def test_a_reply_after_the_item_closed_comes_back_to_the_boards_my_items(
    world, as_, effects, inbox_on
):
    from core.my_items import items_for
    from operations.models import RequestState

    req = request_for(world, "sole_owner")
    _close_request(world, as_, req)
    read_mailbox(
        raw(
            sender=world["sole_owner"].email,
            to=reply_address(world, "sole_owner", req),
            body="Again Againmarkerword",
        )
    )
    email = latest_email()
    assert email.after_closed is True
    req.refresh_from_db()
    assert req.state in (RequestState.RESOLVED, RequestState.CLOSED)  # never reopened by itself
    titles = [i.title for i in items_for(world.user("treasurer"))]
    assert any(t.startswith("Reply after the item closed") for t in titles), titles
    owner_items = [i.title for i in items_for(world.user("sole_owner"))]
    assert not any(t.startswith("Reply after the item closed") for t in owner_items)
    assert "Reply after the item closed" in page(
        as_("sole_owner"), reverse("request_detail", args=[req.pk])
    )
    as_("treasurer").post(
        reverse("thread_post", args=["request", req.pk]), {"body": "Looking again."}
    )
    titles = [i.title for i in items_for(world.user("treasurer"))]
    assert not any(t.startswith("Reply after the item closed") for t in titles)


def _close_request(world, as_, req):
    """Close the request through its own action buttons, as the board would."""
    from operations.models import RequestState

    for action in ("acknowledge", "start", "resolve", "close"):
        req.refresh_from_db()
        if req.state in (RequestState.RESOLVED, RequestState.CLOSED):
            return
        as_("president").post(
            reverse("request_action", args=[req.pk, action]), {"note": "Done (persona)"}
        )
    req.refresh_from_db()
    assert req.state in (RequestState.RESOLVED, RequestState.CLOSED), req.state


# --- inbox.board_voice ------------------------------------------------------------------------


@pytest.mark.scenario("inbox.board_voice")
@pytest.mark.parametrize("who", STAFF_SIDE)
def test_a_board_side_reply_reaches_the_owner_as_the_board(world, as_, effects, inbox_on, who):
    """Posted on the request page: "The board has replied to your request #N"
    to the owner only, naming the request and its home, a link to the reply,
    never its text or the writer; the owner's own board+<code>@ reply
    address; "The board" on the owner's page, the writer on the board side."""
    from comms.models import ThreadMessage

    req = request_for(world, "sole_owner")
    effects.mark()
    response = as_(who).post(
        reverse("thread_post", args=["request", req.pk]),
        {"body": "We fix it Monday Mondayfixmarker."},
    )
    assert response.status_code == 302
    (message,) = messages_on(req)
    assert message.as_board is True and message.author_id == world.user(who).pk
    (msg,) = effects.emailed("sole_owner")
    assert msg.subject.endswith(f"The board has replied to your request #{req.pk}"), msg.subject
    assert msg.to == [world["sole_owner"].email] and not msg.cc and not msg.bcc
    text = all_text(msg)
    assert "Mondayfixmarker" not in text
    assert world[who].person.display_name not in text and world[who].email not in text
    assert "Gate squeaks (persona)" in msg.body
    assert link(reverse("request_detail", args=[req.pk]) + f"#msg-{message.pk}") in msg.body
    assert msg.reply_to == [reply_address(world, "sole_owner", req)]
    owner_page = page(as_("sole_owner"), reverse("request_detail", args=[req.pk]))
    assert "The board" in owner_page and "We fix it Monday Mondayfixmarker." in owner_page
    assert world[who].person.display_name not in owner_page
    board_page = page(as_(who), reverse("request_detail", args=[req.pk]))
    assert "Sent as the board · written by you" in board_page
    assert "Your reply goes to the owner as <strong>The board</strong>" in board_page
    for key in ("tenant", "two_lots", "joint_a"):
        assert not effects.emailed(key), key
    with _sys():
        assert ThreadMessage.objects.filter(
            pk=message.pk, body__contains="Mondayfixmarker"
        ).exists()


@pytest.mark.scenario("inbox.board_voice")
@pytest.mark.parametrize("who", ("joint_a", "joint_b"))
def test_the_board_reply_email_goes_to_the_requester_and_the_co_owner_reads_it_on_the_page(
    world, as_, effects, inbox_on, who
):
    """comms.threads: a request's owner-side email goes to the person who
    raised it; on a request shared with the household (D184) the other joint
    owner follows it too: the email and the reply on the page."""
    req = request_for(world, "joint_a", shared=True)
    effects.mark()
    as_("president").post(
        reverse("thread_post", args=["request", req.pk]), {"body": "On it Onitmarkerword."}
    )
    got = effects.emailed(who)
    if who == "joint_a":
        (msg,) = got
        assert f"has replied to your request #{req.pk}" in msg.subject
        assert msg.reply_to == [reply_address(world, who, req)]
    else:
        (msg,) = got
        assert f"#{req.pk}" in msg.subject and "Onitmarkerword" not in all_text(msg)
        assert "On it Onitmarkerword." in page(as_(who), reverse("request_detail", args=[req.pk]))


@pytest.mark.scenario("inbox.board_voice", persona="joint_b")
def test_a_private_requests_reply_reaches_only_its_raiser(world, as_, effects, inbox_on):
    """D184: joint_a's private request: joint_b is neither emailed nor can
    open it."""
    req = request_for(world, "joint_a")
    effects.mark()
    as_("president").post(
        reverse("thread_post", args=["request", req.pk]), {"body": "On it Onitmarkerword."}
    )
    assert effects.emailed("joint_b") == [] and effects.emailed("joint_a")
    response = as_("joint_b").get(reverse("request_detail", args=[req.pk]))
    assert response.status_code == 404
    assert "Onitmarkerword" not in response.content.decode()


@pytest.mark.scenario("inbox.board_voice")
@pytest.mark.parametrize("who", ("sole_owner", "tenant", "auditor"))
def test_an_internal_note_is_never_emailed_or_shown_on_the_owner_side(
    world, as_, effects, inbox_on, who
):
    req = request_for(world, "sole_owner")
    effects.mark()
    as_("treasurer").post(
        reverse("thread_post", args=["request", req.pk]),
        {"body": "Internal only Internalonlymarker", "internal": "on"},
    )
    (message,) = messages_on(req)
    assert message.internal is True
    assert all("Internalonlymarker" not in all_text(m) for m in effects.emails)
    assert not [m for m in effects.emailed("sole_owner") if "replied" in m.subject]
    response = as_(who).get(reverse("request_detail", args=[req.pk]))
    if who == "tenant":
        assert response.status_code == 404  # another person's request at their home
    else:
        assert response.status_code == 200
        # Internal notes on a request need request.manage (board, manager):
        # never the owner, and not the read-only auditor either.
        assert "Internal only Internalonlymarker" not in response.content.decode(), who


@pytest.mark.scenario("inbox.board_voice", persona="sole_owner")
def test_the_management_company_name_is_the_one_voice_when_set(world, as_, effects, inbox_on):
    from community.models import CommunityProfile

    company = "Brightside Persona Management (fictional)"
    profile = CommunityProfile.get()
    profile.management_company_name = company
    profile.save()
    req = request_for(world, "sole_owner")
    effects.mark()
    as_("manager").post(reverse("thread_post", args=["request", req.pk]), {"body": "Booked."})
    (msg,) = effects.emailed("sole_owner")
    assert f"{company} has replied to your request #{req.pk}" in msg.subject
    assert company in page(as_("sole_owner"), reverse("request_detail", args=[req.pk]))
    assert world["manager"].person.display_name not in all_text(msg)


@pytest.mark.scenario("inbox.board_voice", persona="sole_owner")
def test_with_the_inbox_off_thread_emails_carry_no_reply_address(world, as_, effects):
    req = request_for(world, "sole_owner")
    effects.mark()
    as_("president").post(reverse("thread_post", args=["request", req.pk]), {"body": "Hello"})
    (msg,) = effects.emailed("sole_owner")
    assert msg.reply_to == []


# --- emails.wording ---------------------------------------------------------------------------


@pytest.mark.scenario("emails.wording")
@pytest.mark.parametrize("who", STAFF_SIDE)
def test_the_new_request_email_to_the_board_names_item_home_status_what_to_do_and_link(
    world, effects, who
):
    effects.mark()
    req = request_for(world, "sole_owner", subject="Pond fountain stopped (persona)")
    (msg,) = [m for m in effects.emailed(who) if f"Request #{req.pk}" in m.subject]
    assert msg.subject == f"[Board] Request #{req.pk}: new request"
    assert "Pond fountain stopped (persona)" in msg.body
    assert street(world["sole_owner"].lot) in msg.body
    assert "Status: Submitted." in msg.body and "What to do:" in msg.body
    assert link(reverse("request_detail", args=[req.pk])) in msg.body
    for owner in ("sole_owner", "joint_a", "tenant", "two_lots"):
        assert not [m for m in effects.emailed(owner) if f"Request #{req.pk}" in m.subject]


@pytest.mark.scenario("emails.wording")
@pytest.mark.parametrize("who", ("sole_owner", "joint_a", "two_lots"))
def test_a_declined_topic_email_names_the_topic_reason_and_link(world, as_, effects, who):
    from governance import agenda

    # Set-up: the owner's topic request (the service the topics page calls).
    req = agenda.request_topic(
        lot=agenda.topic_lots(world.user(who))[0],
        title="Speed bumps on Persona Lane",
        actor=world.user(who),
    )
    effects.mark()
    response = as_("president").post(
        reverse("agenda_item", args=[req.agenda_item_id]),
        {"action": "decline_topic", "reason": "The township owns the road."},
    )
    assert response.status_code == 302
    req.refresh_from_db()
    assert req.state == "declined"
    (m,) = effects.emailed(who)
    assert "declined your topic “Speed bumps on Persona Lane”" in m.subject
    assert "The township owns the road." in m.body and "What to do:" in m.body
    assert link(reverse("my_topic_requests")) in m.body
    assert world["president"].person.display_name not in all_text(m)


@pytest.mark.scenario("emails.wording")
@pytest.mark.parametrize("who", P.BOARD)
def test_a_private_agenda_items_consent_email_names_it_by_number_only(world, as_, effects, who):
    from governance import agenda

    # Set-up: the item (the service the agenda page's form calls).
    item = agenda.add_item(
        title="Quokka matter at a persona home",
        private=True,
        private_topic="collections",
        needs_decision=True,
        actor=world.user("secretary"),
    )
    effects.mark()
    response = as_("secretary").post(
        reverse("agenda_item", args=[item.pk]),
        {"action": "send", "path": "consent", "motion_text": "Refer Quokka."},
    )
    assert response.status_code == 302
    got = effects.emailed(who)
    assert got, who
    for m in got:
        assert "Quokka" not in all_text(m)
        assert f"private item #{item.pk}" in m.subject and "What to do:" in m.body
    for key in ("manager", "sole_owner", "auditor"):
        assert not effects.emailed(key), key


# --- inbox.new_item ------------------------------------------------------------------------------


@pytest.fixture
def finance_question(world, inbox_on):
    read_mailbox(
        raw(
            sender=world["sole_owner"].email,
            to=f"finance@{DOMAIN}",
            subject="Late fee question (persona)",
            body="Why was I charged a late fee?",
        )
    )
    return latest_email()


def _new_request_form(world):
    return {
        "kind": "request",
        "person": world["sole_owner"].person.pk,
        "lot": world["sole_owner"].lot.pk,
        "request_type": "billing",
        "subject": "Late fee question (persona)",
        "description": "Why was I charged a late fee?",
    }


def _request_count():
    from operations.models import OwnerRequest

    with _sys():
        return OwnerRequest.objects.count()


@pytest.mark.scenario("inbox.new_item")
@pytest.mark.parametrize("who", STAFF_SIDE)
def test_board_and_manager_make_the_owners_request_from_their_email(
    world, as_, effects, finance_question, who
):
    """finance@ from the owner's checked address: the form is prefilled (a
    billing question), nothing is saved until Save, then the request is the
    owner's own, recorded on the email and audited without its words."""
    from comms.models import InboxActionKind
    from operations.models import OwnerRequest

    client = as_(who)
    url = reverse("inbox_new_item", args=[finance_question.pk])
    before = _request_count()
    html = page(client, url)
    assert "Late fee question (persona)" in html and 'value="billing" selected' in html
    assert _request_count() == before and inbox_actions(finance_question) == []
    assert client.post(url, _new_request_form(world)).status_code == 302
    assert _request_count() == before + 1
    with _sys():
        req = OwnerRequest.objects.latest("pk")
    assert (req.requested_by_id, req.lot_id, req.request_type, req.subject) == (
        world.user("sole_owner").pk,
        world["sole_owner"].lot.pk,
        "billing",
        "Late fee question (persona)",
    )
    (action,) = inbox_actions(finance_question)
    assert (action.kind, action.subject_kind, action.subject_id, action.actor_id) == (
        InboxActionKind.NEW_ITEM,
        "request",
        req.pk,
        world.user(who).pk,
    )
    (event,) = effects.audit("inbox.new_item")
    assert event.metadata["item_id"] == req.pk and "late" not in str(event.metadata).lower()
    assert page(as_("sole_owner"), reverse("request_detail", args=[req.pk]))


@pytest.mark.scenario("inbox.new_item")
@pytest.mark.parametrize("who", others("inbox.new_item", *STAFF_SIDE, "arc_reviewer", "anonymous"))
def test_everyone_else_is_refused_making_an_item_from_an_email_with_403(
    world, as_, finance_question, who
):
    client = as_(who)
    url = reverse("inbox_new_item", args=[finance_question.pk])
    before = _request_count()
    assert client.get(url).status_code == 403
    assert client.post(url, _new_request_form(world)).status_code == 403
    assert _request_count() == before and inbox_actions(finance_question) == []


@pytest.mark.scenario("inbox.new_item", persona="arc_reviewer")
def test_the_arc_reviewer_gets_404_for_an_email_outside_the_arc_tab(world, as_, finance_question):
    url = reverse("inbox_new_item", args=[finance_question.pk])
    before = _request_count()
    assert as_("arc_reviewer").get(url).status_code == 404
    assert as_("arc_reviewer").post(url, _new_request_form(world)).status_code == 404
    assert _request_count() == before


@pytest.mark.scenario("inbox.new_item", persona="anonymous")
def test_nobody_signed_in_is_sent_to_sign_in_from_the_new_item_form(world, as_, finance_question):
    before = _request_count()
    response = as_("anonymous").post(
        reverse("inbox_new_item", args=[finance_question.pk]), _new_request_form(world)
    )
    assert to_sign_in(response) and _request_count() == before


@pytest.mark.scenario("inbox.new_item", persona="director")
def test_the_director_makes_no_item_for_their_own_household_another_board_member_does(
    world, as_, effects, inbox_on
):
    """D65: the director's own email about their own home is another board
    member's to file."""
    read_mailbox(raw(sender=world["director"].email, subject="My gate (persona)"))
    email = latest_email()
    form = {
        "kind": "request",
        "person": world["director"].person.pk,
        "lot": world["director"].lot.pk,
        "request_type": "general",
        "subject": "My gate (persona)",
        "description": "The gate sticks.",
    }
    before = _request_count()
    as_("director").post(reverse("inbox_new_item", args=[email.pk]), form)
    assert _request_count() == before and inbox_actions(email) == []
    as_("treasurer").post(reverse("inbox_new_item", args=[email.pk]), form)
    assert _request_count() == before + 1


@pytest.mark.scenario("inbox.new_item", persona="president")
def test_no_item_for_a_home_the_sender_does_not_belong_to(world, as_, finance_question):
    form = {**_new_request_form(world), "lot": world["two_lots"].lot.pk}
    before = _request_count()
    as_("president").post(reverse("inbox_new_item", args=[finance_question.pk]), form)
    assert _request_count() == before and inbox_actions(finance_question) == []


@pytest.fixture
def arc_email(world, inbox_on):
    read_mailbox(
        raw(
            sender=world["sole_owner"].email,
            to=f"arc@{DOMAIN}",
            subject="New cedar fence (persona)",
            body="Plans attached.",
        )
    )
    email = latest_email()
    return email


def _arc_from_email(world, as_, email):
    from arc.models import ArcRequest

    html = page(as_("manager"), reverse("inbox_new_item", args=[email.pk]))
    assert 'name="title" value="New cedar fence (persona)"' in html  # arc@ opens the ARC form
    response = as_("manager").post(
        reverse("inbox_new_item", args=[email.pk]),
        {
            "kind": "arc",
            "person": world["sole_owner"].person.pk,
            "lot": world["sole_owner"].lot.pk,
            "title": "New cedar fence (persona)",
            "description": "Plans attached.",
        },
    )
    assert response.status_code == 302
    with _sys():
        return ArcRequest.objects.get(title="New cedar fence (persona)")


@pytest.mark.scenario("inbox.new_item")
@pytest.mark.parametrize("who", ("arc_reviewer", "president"))
def test_an_arc_request_from_email_starts_its_clock_when_marked_received_complete(
    world, as_, arc_email, who
):
    from arc.models import ArcState

    req = _arc_from_email(world, as_, arc_email)
    assert req.state == ArcState.SUBMITTED and req.complete_at is None and req.review_due_on is None
    assert as_(who).post(reverse("arc_action", args=[req.pk, "accept"])).status_code == 302
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW and req.complete_at is not None


@pytest.mark.scenario("inbox.new_item", persona="manager")
def test_the_manager_cannot_mark_an_arc_request_from_email_received_complete(world, as_, arc_email):
    from arc.models import ArcState

    req = _arc_from_email(world, as_, arc_email)
    as_("manager").post(reverse("arc_action", args=[req.pk, "accept"]))
    req.refresh_from_db()
    assert req.state == ArcState.SUBMITTED and req.complete_at is None


@pytest.mark.scenario("inbox.new_item", persona="manager")
def test_add_to_an_item_puts_the_email_on_the_owners_request_through_its_scoping(
    world, as_, effects, inbox_on
):
    from comms.models import InboxState

    req = request_for(world, "sole_owner")
    read_mailbox(raw(sender=world["sole_owner"].email, subject="More about the gate (persona)"))
    email = latest_email()
    client = as_("manager")
    missing = client.post(
        reverse("inbox_add", args=[email.pk]), {"kind": "request", "subject_id": 999999}
    )
    assert missing.status_code == 404 and state_of(email) == InboxState.INBOX
    client.post(reverse("inbox_add", args=[email.pk]), {"kind": "request", "subject_id": req.pk})
    assert state_of(email) == InboxState.ON_THREAD
    (message,) = messages_on(req)
    assert (message.author_id, message.added_by_id) == (
        world.user("sole_owner").pk,
        world.user("manager").pk,
    )


@pytest.mark.scenario("inbox.new_item", persona="treasurer")
def test_the_treasurer_never_adds_an_email_to_their_own_request_and_it_is_audited(
    world, as_, effects, inbox_on
):
    from comms.models import InboxState

    req = request_for(world, "treasurer")
    email = other_mail(subject="Your gate (persona)", sender="contractor@else.example")
    effects.mark()
    as_("treasurer").post(
        reverse("inbox_add", args=[email.pk]), {"kind": "request", "subject_id": req.pk}
    )
    assert messages_on(req) == [] and state_of(email) == InboxState.INBOX
    (refusal,) = effects.audit("policy.own_matter_refused")
    assert refusal.actor_id == world.user("treasurer").pk


# --- inbox.file_block_junk ---------------------------------------------------------------------


def _tag(key="other"):
    from comms.models import InboxTag

    with _sys():
        return InboxTag.objects.get(name_key=key)


def _blocked():
    from comms.models import InboxBlockedSender

    with _sys():
        return list(InboxBlockedSender.objects.all())


@pytest.mark.scenario("inbox.file_block_junk")
@pytest.mark.parametrize("who", STAFF_SIDE)
def test_board_and_manager_file_an_email_and_it_stays_searchable(
    world, as_, effects, inbox_on, who
):
    from comms.models import InboxActionKind, InboxState

    email = other_mail(subject="Newsletter (persona)", sender="news@letters.example")
    client = as_(who)
    assert (
        client.post(reverse("inbox_file", args=[email.pk]), {"tags": [_tag().pk]}).status_code
        == 302
    )
    assert state_of(email) == InboxState.FILED
    (action,) = inbox_actions(email)
    assert (action.kind, action.actor_id) == (InboxActionKind.FILE, world.user(who).pk)
    assert "Newsletter (persona)" not in page(client, reverse("inbox"), {"view": "unsorted"})
    assert "Newsletter (persona)" in page(
        client, reverse("inbox"), {"view": "filed", "q": "newsletter"}
    )
    (event,) = effects.audit("inbox.filed")
    assert "letters.example" not in str(event.metadata)


@pytest.mark.scenario("inbox.file_block_junk")
@pytest.mark.parametrize("who", STAFF_SIDE)
def test_board_and_manager_block_a_junk_domain_and_delete_the_junk(
    world, as_, effects, inbox_on, who
):
    from comms.models import InboxState

    email = other_mail(subject="Cheap pills (persona)", sender="spam@pills.example")
    client = as_(who)
    client.post(reverse("inbox_block", args=[email.pk]), {"scope": "domain"})
    assert [b.value for b in _blocked()] == ["@pills.example"]  # the whole domain
    client.post(reverse("inbox_delete", args=[email.pk]))
    assert state_of(email) == InboxState.JUNK_DELETED
    assert effects.audit("inbox.blocked")
    # The next email from that domain is skipped by the reader.
    before = email_count()
    result = read_mailbox(raw(sender="more@pills.example", subject="Again"))
    assert result["imported"] == 0 and email_count() == before


@pytest.mark.scenario("inbox.file_block_junk")
@pytest.mark.parametrize(
    "who", others("inbox.file_block_junk", *STAFF_SIDE, "arc_reviewer", "anonymous")
)
def test_everyone_else_is_refused_filing_blocking_and_deleting_with_403(world, as_, inbox_on, who):
    from comms.models import InboxState

    email = other_mail()
    client = as_(who)
    assert (
        client.post(reverse("inbox_file", args=[email.pk]), {"tags": [_tag().pk]}).status_code
        == 403
    )
    assert (
        client.post(reverse("inbox_block", args=[email.pk]), {"scope": "domain"}).status_code == 403
    )
    assert client.post(reverse("inbox_delete", args=[email.pk])).status_code == 403
    assert state_of(email) == InboxState.INBOX and _blocked() == [] and inbox_actions(email) == []


@pytest.mark.scenario("inbox.file_block_junk", persona="arc_reviewer")
def test_the_arc_reviewer_gets_404_filing_other_email_and_403_blocking_or_deleting(
    world, as_, inbox_on
):
    from comms.models import InboxState

    email = other_mail()
    client = as_("arc_reviewer")
    assert (
        client.post(reverse("inbox_file", args=[email.pk]), {"tags": [_tag().pk]}).status_code
        == 404
    )
    assert (
        client.post(reverse("inbox_block", args=[email.pk]), {"scope": "domain"}).status_code == 403
    )
    assert client.post(reverse("inbox_delete", args=[email.pk])).status_code == 403
    assert state_of(email) == InboxState.INBOX and _blocked() == []


@pytest.mark.scenario("inbox.file_block_junk", persona="anonymous")
def test_nobody_signed_in_is_sent_to_sign_in_from_file_block_and_delete(world, as_, inbox_on):
    from comms.models import InboxState

    email = other_mail()
    for name in ("inbox_file", "inbox_block", "inbox_delete"):
        assert to_sign_in(as_("anonymous").post(reverse(name, args=[email.pk]))), name
    assert state_of(email) == InboxState.INBOX


@pytest.mark.scenario("inbox.file_block_junk")
@pytest.mark.parametrize("who", ("sole_owner", "joint_a", "paper_owner"))
def test_a_known_owners_address_and_domain_are_never_blocked(world, as_, inbox_on, who):
    read_mailbox(raw(sender=world[who].email, subject="Hello board (persona)"))
    email = latest_email()
    as_("president").post(reverse("inbox_block", args=[email.pk]), {"scope": "address"})
    as_("president").post(reverse("inbox_block", args=[email.pk]), {"scope": "domain"})
    assert _blocked() == []


@pytest.mark.scenario("inbox.file_block_junk", persona="sole_owner")
def test_mail_that_became_part_of_an_item_is_never_deleted_as_junk(world, as_, inbox_on):
    from comms.models import InboxState

    req = request_for(world, "sole_owner")
    read_mailbox(raw(sender=world["sole_owner"].email, subject="About the gate (persona)"))
    email = latest_email()
    as_("manager").post(
        reverse("inbox_add", args=[email.pk]), {"kind": "request", "subject_id": req.pk}
    )
    as_("president").post(reverse("inbox_delete", args=[email.pk]))
    assert state_of(email) == InboxState.ON_THREAD and len(messages_on(req)) == 1


# --- inbox.link_save_address ---------------------------------------------------------------------

NEW_ADDRESS = "roof.letters@newmail.example"


def _saved(world, key):
    from community.models import ContactMethod

    with _sys():
        return ContactMethod.objects.filter(person=world[key].person, value=NEW_ADDRESS).exists()


@pytest.mark.scenario("inbox.link_save_address")
@pytest.mark.parametrize("who", ("president", "treasurer", "secretary", "manager"))
def test_board_and_manager_link_an_email_and_save_the_new_address(
    world, as_, effects, inbox_on, who
):
    """Their sign-in is the fresh check saving needs; the audit keeps a keyed
    hash of the address, never the address."""
    from comms.models import InboxActionKind

    read_mailbox(raw(sender=NEW_ADDRESS, subject="New address (persona)"))
    email = latest_email()
    response = as_(who).post(
        reverse("inbox_link", args=[email.pk]),
        {"person": world["sole_no_login"].person.pk, "save_address": "1"},
    )
    assert response.status_code == 302
    assert _saved(world, "sole_no_login")
    kinds = {a.kind for a in inbox_actions(email)}
    assert InboxActionKind.SAVE_ADDRESS in kinds
    (event,) = effects.audit("inbox.address_saved")
    assert "newmail.example" not in str(event.metadata) and event.metadata["address_hash"]


@pytest.mark.scenario("inbox.link_save_address", persona="director")
def test_the_director_never_saves_an_address_onto_their_own_household_and_it_is_audited(
    world, as_, effects, inbox_on
):
    read_mailbox(raw(sender=NEW_ADDRESS, subject="New address (persona)"))
    email = latest_email()
    effects.mark()
    as_("director").post(
        reverse("inbox_link", args=[email.pk]),
        {"person": world["sole_no_login"].person.pk, "save_address": "1"},
    )
    assert not _saved(world, "sole_no_login")
    assert effects.audit("policy.own_matter_refused")
    assert not effects.audit("inbox.address_saved")


@pytest.mark.scenario("inbox.link_save_address")
@pytest.mark.parametrize("who", others("inbox.link_save_address", *P.BOARD, "manager", "anonymous"))
def test_everyone_else_is_refused_linking_or_saving_an_address(world, as_, inbox_on, who):
    read_mailbox(raw(sender=NEW_ADDRESS, subject="New address (persona)"))
    email = latest_email()
    response = as_(who).post(
        reverse("inbox_link", args=[email.pk]),
        {"person": world["sole_no_login"].person.pk, "save_address": "1"},
    )
    assert response.status_code == (404 if who == "arc_reviewer" else 403)
    assert not _saved(world, "sole_no_login") and inbox_actions(email) == []


@pytest.mark.scenario("inbox.link_save_address", persona="arc_reviewer")
def test_the_arc_reviewer_works_arc_mail_but_gets_404_linking_it_to_a_person(
    world, as_, effects, inbox_on
):
    """inbox.act on the arc@ tab, but people are outside the reviewer's
    scope: the person is looked up through it first (404), so nothing is
    linked or saved."""
    from community.models import ContactMethod

    # A known sender, so the email is on the arc@ tab the reviewer works.
    read_mailbox(
        raw(sender=world["sole_owner"].email, to=f"arc@{DOMAIN}", subject="Fence plans (persona)")
    )
    email = latest_email()
    assert as_("arc_reviewer").get(reverse("inbox_email", args=[email.pk])).status_code == 200
    effects.mark()
    response = as_("arc_reviewer").post(
        reverse("inbox_link", args=[email.pk]),
        {"person": world["joint_a"].person.pk, "save_address": "1"},
    )
    assert response.status_code == 404
    with _sys():
        assert not ContactMethod.objects.filter(
            person=world["joint_a"].person, value=world["sole_owner"].email
        ).exists()
    assert inbox_actions(email) == []
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("inbox.link_save_address", persona="anonymous")
def test_nobody_signed_in_cannot_link_or_save_an_address(world, as_, inbox_on):
    read_mailbox(raw(sender=NEW_ADDRESS, subject="New address (persona)"))
    email = latest_email()
    response = as_("anonymous").post(
        reverse("inbox_link", args=[email.pk]),
        {"person": world["sole_no_login"].person.pk, "save_address": "1"},
    )
    assert to_sign_in(response) and not _saved(world, "sole_no_login")


# --- inbox.settings_purge ----------------------------------------------------------------------

COMPANY = "Brightside Persona Management (fictional)"


@pytest.mark.scenario("inbox.settings_purge")
@pytest.mark.parametrize("who", P.BOARD)
def test_a_board_member_saves_the_inbox_settings(world, as_, effects, inbox_on, who):
    from community.models import CommunityProfile

    response = as_(who).post(
        reverse("inbox_settings_save"), {"company": COMPANY, "keep_months": "24"}
    )
    assert response.status_code == 302
    profile = CommunityProfile.get()
    assert (profile.management_company_name, profile.inbox_keep_originals_months) == (COMPANY, 24)
    assert "Association inbox" in page(as_(who), reverse("community_settings"))


@pytest.mark.scenario("inbox.settings_purge")
@pytest.mark.parametrize("who", ("manager", "auditor"))
def test_the_manager_and_auditor_read_the_inbox_settings_but_cannot_save_them(
    world, as_, effects, inbox_on, who
):
    from community.models import CommunityProfile

    effects.mark()
    before = CommunityProfile.get().inbox_keep_originals_months
    assert "Association inbox" in page(as_(who), reverse("community_settings"))
    response = as_(who).post(
        reverse("inbox_settings_save"), {"company": COMPANY, "keep_months": "24"}
    )
    assert response.status_code == 403
    profile = CommunityProfile.get()
    assert (
        profile.inbox_keep_originals_months == before and profile.management_company_name != COMPANY
    )
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("inbox.settings_purge")
@pytest.mark.parametrize(
    "who", others("inbox.settings_purge", *P.BOARD, "manager", "auditor", "anonymous")
)
def test_everyone_else_is_refused_the_inbox_settings_and_purge_with_403(world, as_, inbox_on, who):
    from community.models import CommunityProfile

    client = as_(who)
    assert client.get(reverse("community_settings")).status_code == 403
    assert client.post(reverse("inbox_settings_save"), {"company": COMPANY}).status_code == 403
    assert client.post(reverse("inbox_purge"), {"months": "24"}).status_code == 403
    assert CommunityProfile.get().management_company_name != COMPANY and inbox_actions() == []


@pytest.mark.scenario("inbox.settings_purge", persona="anonymous")
def test_nobody_signed_in_is_sent_to_sign_in_from_settings_and_purge(world, as_, inbox_on):
    assert to_sign_in(as_("anonymous").post(reverse("inbox_purge"), {"months": "24"}))
    assert to_sign_in(as_("anonymous").post(reverse("inbox_settings_save"), {"keep_months": "6"}))
    assert inbox_actions() == []


def _purges(kind):
    from comms.models import InboxAction

    with _sys():
        return list(InboxAction.objects.filter(kind=kind))


@pytest.mark.scenario("inbox.settings_purge", persona="president")
def test_at_medium_a_board_member_purges_stored_originals_alone(world, as_, effects, inbox_on):
    from comms.models import InboxActionKind
    from core import security_level

    security_level.set_initial(security_level.MEDIUM)
    assert as_("manager").post(reverse("inbox_purge"), {"months": "24"}).status_code == 403
    assert _purges(InboxActionKind.PURGE_ORIGINALS) == []
    as_("president").post(reverse("inbox_purge"), {"months": "24"})
    (purge,) = _purges(InboxActionKind.PURGE_ORIGINALS)
    assert (purge.actor_id, purge.months) == (world.user("president").pk, 24)
    assert effects.audit("inbox.purged")


@pytest.mark.scenario("inbox.settings_purge", persona="treasurer")
def test_at_high_a_second_board_member_agrees_to_the_purge_never_the_proposer(
    world, as_, effects, inbox_on
):
    from comms.models import InboxActionKind
    from core import security_level

    security_level.set_initial(security_level.HIGH)
    as_("president").post(reverse("inbox_purge"), {"months": "24"})
    assert _purges(InboxActionKind.PURGE_ORIGINALS) == []
    (proposal,) = _purges(InboxActionKind.PURGE_PROPOSE)
    as_("president").post(reverse("inbox_purge_decide", args=[proposal.pk]))
    assert _purges(InboxActionKind.PURGE_ORIGINALS) == []
    assert as_("manager").post(reverse("inbox_purge_decide", args=[proposal.pk])).status_code == 403
    as_("treasurer").post(reverse("inbox_purge_decide", args=[proposal.pk]))
    (purge,) = _purges(InboxActionKind.PURGE_ORIGINALS)
    assert purge.answers_id == proposal.pk and purge.months == 24


@pytest.mark.scenario("inbox.settings_purge", persona="president")
def test_inbound_email_records_are_append_only(world, inbox_on):
    from comms.models import InboundEmail
    from core.append_only import AppendOnlyError

    email = other_mail()
    with pytest.raises((AppendOnlyError, PermissionError)), _sys():
        email.delete()
    with pytest.raises((AppendOnlyError, PermissionError)), _sys():
        email.subject = "Changed"
        email.save()
    with _sys():
        assert InboundEmail.objects.get(pk=email.pk).subject == "Cheap pills (persona)"


# --- inbox.speed --------------------------------------------------------------------------------


def _in_days(n: int) -> str:
    """A date relative to the community's today, as the date field sends it."""
    return (timezone.localdate() + datetime.timedelta(days=n)).isoformat()


@pytest.mark.scenario("inbox.speed")
@pytest.mark.parametrize("who", STAFF_SIDE)
def test_board_and_manager_claim_an_email_and_others_see_who_handles_it(
    world, as_, effects, inbox_on, who
):
    from comms import inbox_speed
    from comms.models import InboxActionKind

    email = other_mail(subject="Pool vendor invoice (persona)")
    assert as_(who).post(reverse("inbox_claim", args=[email.pk])).status_code == 302
    claim = inbox_speed.current_claim(email)
    assert (claim.kind, claim.actor_id) == (InboxActionKind.CLAIM, world.user(who).pk)
    (event,) = effects.audit("inbox.claimed")
    assert event.actor_id == world.user(who).pk
    mine = page(as_(who), reverse("inbox"), {"view": "unsorted"})
    assert f'data-testid="assigned-email-{email.pk}">You<' in mine  # Assigned to (D200)
    viewer = "secretary" if who != "secretary" else "president"
    theirs = page(as_(viewer), reverse("inbox"), {"view": "unsorted", "show": "assigned"})
    assert "Pool vendor invoice (persona)" in theirs
    assert f'data-testid="assigned-email-{email.pk}"><span class="muted">' not in theirs


@pytest.mark.scenario("inbox.speed")
@pytest.mark.parametrize("who", STAFF_SIDE)
def test_board_and_manager_snooze_an_email_off_the_waiting_tabs_until_its_date(
    world, as_, effects, inbox_on, who
):
    from comms import inbox_ui
    from comms.models import InboxActionKind

    email = other_mail(subject="Pool vendor invoice (persona)")
    as_(who).post(
        reverse("inbox_snooze", args=[email.pk]), {"until": _in_days(3), "note": "Call back"}
    )
    (snooze,) = [a for a in inbox_actions(email) if a.kind == InboxActionKind.SNOOZE]
    assert snooze.until == timezone.localdate() + datetime.timedelta(days=3)
    assert snooze.actor_id == world.user(who).pk and effects.audit("inbox.snoozed")
    assert not inbox_ui._waiting(world.user("treasurer")).filter(pk=email.pk).exists()
    assert f'data-testid="snoozed-{email.pk}"' in page(
        as_(who), reverse("inbox"), {"view": "snoozed"}
    )


@pytest.mark.scenario("inbox.speed", persona="manager")
def test_a_snoozed_email_comes_back_on_its_date_to_the_setters_my_items_only(
    world, as_, inbox_on, monkeypatch
):
    from comms import inbox_speed
    from core.my_items import items_for

    email = other_mail()
    as_("manager").post(reverse("inbox_snooze", args=[email.pk]), {"until": _in_days(3)})
    assert not [i for i in items_for(world.user("manager")) if i.area == "Inbox"]
    later = timezone.localdate() + datetime.timedelta(days=3)
    monkeypatch.setattr(inbox_speed, "_today", lambda: later)  # the date passed, not the clock
    mine = [i for i in items_for(world.user("manager")) if i.area == "Inbox"]
    assert [i.title for i in mine] == ["A snoozed email is back"]
    assert not [i for i in items_for(world.user("president")) if i.area == "Inbox"]


@pytest.mark.scenario("inbox.speed")
@pytest.mark.parametrize("who", ("manager", "treasurer"))
def test_taking_over_a_claimed_email_needs_a_note_and_tells_the_holder_without_text(
    world, as_, effects, inbox_on, who
):
    from comms import inbox_speed
    from comms.models import InboxActionKind

    email = other_mail(subject="Private subject Takeovermarker (persona)")
    as_("president").post(reverse("inbox_claim", args=[email.pk]))
    as_(who).post(reverse("inbox_claim", args=[email.pk]), {"note": ""})
    assert inbox_speed.current_claim(email).actor_id == world.user("president").pk
    effects.mark()
    as_(who).post(reverse("inbox_claim", args=[email.pk]), {"note": "Board asked me to"})
    claim = inbox_speed.current_claim(email)
    assert (claim.kind, claim.actor_id, claim.note) == (
        InboxActionKind.TAKE_OVER,
        world.user(who).pk,
        "Board asked me to",
    )
    (told,) = effects.emailed("president")
    assert "Takeovermarker" not in all_text(told) and STRANGER not in all_text(told)
    assert effects.audit("inbox.taken_over")


@pytest.mark.scenario("inbox.speed", persona="president")
def test_only_the_holder_stops_handling_an_email(world, as_, inbox_on):
    from comms import inbox_speed

    email = other_mail()
    as_("manager").post(reverse("inbox_claim", args=[email.pk]))
    as_("president").post(reverse("inbox_release", args=[email.pk]))
    assert inbox_speed.current_claim(email).actor_id == world.user("manager").pk
    as_("manager").post(reverse("inbox_release", args=[email.pk]))
    assert inbox_speed.current_claim(email) is None


@pytest.mark.scenario("inbox.speed")
@pytest.mark.parametrize("who", others("inbox.speed", *STAFF_SIDE, "arc_reviewer", "anonymous"))
def test_everyone_else_is_refused_claim_snooze_and_reminders_with_403(world, as_, inbox_on, who):
    from comms import inbox_speed

    email = other_mail()
    client = as_(who)
    assert client.post(reverse("inbox_claim", args=[email.pk])).status_code == 403
    assert (
        client.post(reverse("inbox_snooze", args=[email.pk]), {"until": _in_days(3)}).status_code
        == 403
    )
    assert (
        client.post(reverse("inbox_follow_up", args=[email.pk]), {"until": _in_days(3)}).status_code
        == 403
    )
    assert inbox_speed.current_claim(email) is None and inbox_actions(email) == []


@pytest.mark.scenario("inbox.speed", persona="arc_reviewer")
def test_the_arc_reviewer_sets_reminders_on_arc_mail_but_never_claims_or_snoozes(
    world, as_, inbox_on
):
    from comms import inbox_speed
    from comms.models import InboxActionKind

    read_mailbox(
        raw(sender=world["joint_a"].email, to=f"arc@{DOMAIN}", subject="Deck plans (persona)")
    )
    email = latest_email()
    client = as_("arc_reviewer")
    assert client.post(reverse("inbox_claim", args=[email.pk])).status_code == 403
    assert (
        client.post(reverse("inbox_snooze", args=[email.pk]), {"until": _in_days(2)}).status_code
        == 403
    )
    client.post(
        reverse("inbox_follow_up", args=[email.pk]), {"until": _in_days(2), "note": "Chase"}
    )
    assert [a.kind for a in inbox_actions(email)] == [InboxActionKind.FOLLOW_UP]
    assert inbox_speed.current_claim(email) is None


@pytest.mark.scenario("inbox.speed", persona="director")
def test_the_director_never_claims_snoozes_or_follows_up_their_households_email(
    world, as_, effects, inbox_on
):
    """D65: mail from the co-owner of the director's shared home; each step
    refused and audited by its action name; the president may handle it."""
    from comms import inbox_speed

    read_mailbox(raw(sender=world["sole_no_login"].email, subject="About our roof (persona)"))
    email = latest_email()
    client = as_("director")
    client.post(reverse("inbox_claim", args=[email.pk]))
    client.post(reverse("inbox_snooze", args=[email.pk]), {"until": _in_days(3)})
    client.post(reverse("inbox_follow_up", args=[email.pk]), {"until": _in_days(3)})
    assert inbox_speed.current_claim(email) is None and inbox_actions(email) == []
    refusals = effects.audit("policy.own_matter_refused")
    assert {e.metadata.get("action") for e in refusals} >= {"claim", "snooze", "follow_up"}
    assert all(e.actor_id == world.user("director").pk for e in refusals)
    as_("president").post(reverse("inbox_claim", args=[email.pk]))
    assert inbox_speed.current_claim(email).actor_id == world.user("president").pk


@pytest.mark.scenario("inbox.speed")
@pytest.mark.parametrize("who", P.BOARD)
def test_a_board_member_keeps_a_filing_rule_that_only_suggests(world, as_, effects, inbox_on, who):
    from comms.models import InboxFilingRule, InboxState

    client = as_(who)
    client.post(
        reverse("inbox_rule_create"),
        {
            "name": "Pool vendor",
            "match": "domain",
            "value": "@Pool.Example",
            "tag": _tag().pk,
            "precheck": "1",
        },
    )
    with _sys():
        rule = InboxFilingRule.objects.get()
    assert (rule.value, rule.precheck, rule.created_by_id) == (
        "pool.example",
        True,
        world.user(who).pk,
    )
    assert effects.audit("inbox.rule_created")
    email = other_mail(sender="billing@mail.pool.example", subject="Invoice (persona)")
    html = page(client, reverse("inbox_email", args=[email.pk]))
    assert "Pool vendor" in html and "A rule only suggests" in html
    assert state_of(email) == InboxState.INBOX and inbox_actions(email) == []


@pytest.mark.scenario("inbox.speed")
@pytest.mark.parametrize("who", P.BOARD)
def test_a_board_member_keeps_a_saved_reply_the_manager_uses_on_a_thread(
    world, as_, effects, inbox_on, who
):
    from comms.models import InboxSavedReply

    as_(who).post(
        reverse("inbox_reply_save"),
        {"title": "Gate fixed", "body": "Hello {name}, the gate at {home} is fixed."},
    )
    with _sys():
        reply = InboxSavedReply.objects.get()
    assert effects.audit("inbox.saved_reply_created")
    req = request_for(world, "sole_owner")
    url = reverse("request_detail", args=[req.pk])
    html = page(as_("manager"), url, {"saved_reply": reply.pk, "for": f"request-{req.pk}"})
    assert 'data-testid="saved-replies"' in html
    name = world["sole_owner"].person.display_name
    assert f"Hello {name}, the gate at" in html and "is fixed." in html
    assert messages_on(req) == []  # nothing is sent by itself
    owner_html = page(as_("sole_owner"), url, {"saved_reply": reply.pk})
    assert 'data-testid="saved-replies"' not in owner_html and "is fixed." not in owner_html


@pytest.mark.scenario("inbox.speed")
@pytest.mark.parametrize(
    "who", ("manager", "auditor", "arc_reviewer", "sole_owner", "tenant", "sysadmin")
)
def test_only_the_board_keeps_rules_saved_replies_and_the_daily_email_choice(
    world, as_, inbox_on, who
):
    from comms.models import InboxDigestChoice, InboxFilingRule, InboxSavedReply

    client = as_(who)
    rule = client.post(
        reverse("inbox_rule_create"),
        {"name": "R", "match": "domain", "value": "x.example", "tag": _tag().pk},
    )
    reply = client.post(reverse("inbox_reply_save"), {"title": "T", "body": "B"})
    digest = client.post(reverse("inbox_digest_choice"), {"daily": "0"})
    assert (rule.status_code, reply.status_code, digest.status_code) == (403, 403, 403)
    with _sys():
        assert not InboxFilingRule.objects.exists() and not InboxSavedReply.objects.exists()
        assert not InboxDigestChoice.objects.exists()


@pytest.mark.scenario("inbox.speed", persona="anonymous")
def test_nobody_signed_in_is_sent_to_sign_in_from_the_speed_actions(world, as_, inbox_on):
    email = other_mail()
    for url in (
        reverse("inbox_claim", args=[email.pk]),
        reverse("inbox_rule_create"),
        reverse("inbox_reply_save"),
    ):
        assert to_sign_in(as_("anonymous").post(url)), url
    assert inbox_actions() == []


@pytest.mark.scenario("inbox.speed")
@pytest.mark.parametrize("who", (*P.BOARD, "manager", "auditor", "sole_owner"))
def test_the_daily_inbox_email_reaches_board_members_with_numbers_only(
    world, as_, effects, inbox_on, who
):
    """The daily email (the worker's morning task; no page sends it): board
    members who did not turn it off, counts and numbers, never a subject,
    sender or text; the treasurer turned theirs off on the Inbox page."""
    from comms import inbox_speed

    email = other_mail(
        subject="Private subject Privatesubjectmarker (persona)",
        sender="secret.sender@else.example",
    )
    as_("treasurer").post(reverse("inbox_digest_choice"), {"daily": "0"})
    effects.mark()
    sent = inbox_speed.send_daily()
    assert sent == len(effects.emails) == len(P.BOARD) - 1
    got = effects.emailed(who)
    if who in P.BOARD and who != "treasurer":
        (msg,) = got
        assert "Waiting: 1" in msg.body and f"Email #{email.pk}" in msg.body
        assert link(reverse("inbox")) in msg.body
        assert "Privatesubjectmarker" not in all_text(msg) and "secret.sender" not in all_text(msg)
    else:
        assert got == [], who
    assert effects.audit("inbox.digest_sent")


# --- inbox.type_ahead_phishing -----------------------------------------------------------------


@pytest.mark.scenario("inbox.type_ahead_phishing")
@pytest.mark.parametrize("who", STAFF_SIDE)
def test_board_and_manager_find_items_as_they_type_within_their_scope(world, as_, inbox_on, who):
    req = request_for(world, "sole_owner", subject="Bravo gate (persona)")
    email = other_mail(subject="About a gate")
    client = as_(who)
    bulk = page(client, reverse("inbox_find_items"), {"q": "Bravo"})
    assert "Bravo gate (persona)" in bulk
    one = page(
        client, reverse("inbox_find_items"), {"q": "Bravo", "for": "email", "email": email.pk}
    )
    assert reverse("inbox_add", args=[email.pk]) in one and f"request:{req.pk}" in one
    assert inbox_actions(email) == []  # finding adds nothing


@pytest.mark.scenario("inbox.type_ahead_phishing")
@pytest.mark.parametrize(
    "who", others("inbox.type_ahead_phishing", *STAFF_SIDE, "arc_reviewer", "anonymous")
)
def test_everyone_else_is_refused_the_type_ahead_with_403(world, as_, effects, inbox_on, who):
    request_for(world, "sole_owner", subject="Bravo gate (persona)")
    email = other_mail(subject="About a gate")
    effects.mark()
    client = as_(who)
    bulk = client.get(reverse("inbox_find_items"), {"q": "Bravo"})
    one = client.get(reverse("inbox_find_items"), {"q": "Bravo", "for": "email", "email": email.pk})
    assert (bulk.status_code, one.status_code) == (403, 403)
    assert b"Bravo gate" not in bulk.content + one.content
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("inbox.type_ahead_phishing", persona="arc_reviewer")
def test_the_arc_reviewer_is_refused_the_type_ahead_outside_the_arc_tab(
    world, as_, effects, inbox_on
):
    email = other_mail()
    effects.mark()
    client = as_("arc_reviewer")
    assert client.get(reverse("inbox_find_items"), {"q": "gate"}).status_code == 403
    one = client.get(reverse("inbox_find_items"), {"q": "gate", "for": "email", "email": email.pk})
    assert one.status_code == 404
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("inbox.type_ahead_phishing", persona="anonymous")
def test_nobody_signed_in_is_sent_to_sign_in_from_the_type_ahead(world, as_, inbox_on):
    response = as_("anonymous").get(reverse("inbox_find_items"), {"q": "gate"})
    assert to_sign_in(response) and b"gate" not in response.content.lower()


@pytest.fixture
def phishing(world, inbox_on):
    """The treasurer's name from a look-alike domain asking to change bank
    details urgently."""
    read_mailbox(
        raw(
            sender="treasurer.office@0akcreek-persona.example",
            name=world["treasurer"].person.display_name,
            subject="Urgent: new bank details",
            body="Please change the bank account for our dues today, urgently.",
        )
    )
    return latest_email()


@pytest.mark.scenario("inbox.type_ahead_phishing")
@pytest.mark.parametrize("who", INBOX_READERS)
def test_a_look_alike_sender_shows_possible_phishing_with_reasons_and_is_never_moved(
    world, as_, phishing, who
):
    from comms.models import InboxState

    html = page(as_(who), reverse("inbox_email", args=[phishing.pk]))
    assert "Possible phishing" in html
    assert "Possible phishing" in page(as_(who), reverse("inbox"), {"view": "unsorted"})
    assert state_of(phishing) == InboxState.INBOX and inbox_actions(phishing) == []


@pytest.mark.scenario("inbox.type_ahead_phishing")
@pytest.mark.parametrize("who", ("sole_owner", "tenant", "two_lots"))
def test_owners_and_contacts_never_see_the_email_or_its_warning(world, as_, effects, phishing, who):
    effects.mark()
    response = as_(who).get(reverse("inbox_email", args=[phishing.pk]))
    assert response.status_code == 403 and b"Possible phishing" not in response.content
    assert effects.nothing_changed(), effects.changes()


# --- inbox.first_connection (D171) -------------------------------------------------------------

FIRST = {
    "INBOX_IMAP_HOST": "imap.persona-mail.example",
    "INBOX_IMAP_PORT": "993",
    "INBOX_IMAP_USER": REPLY,
    "INBOX_IMAP_PASSWORD": "app-" + "pass-PERSONA-d171",  # nosec B105 - fictional
    "INBOX_IMAP_FOLDER": "INBOX",
    "INBOX_REPLY_ADDRESS": REPLY,
}


@pytest.fixture
def no_inbox_yet(world, settings, monkeypatch):
    """Nothing on the server or in Keys and connections yet; the IMAP server
    is a fake that accepts the fictional password."""
    from comms.tests.fake_imap import FakeMailbox
    from core import credential_checks, credentials, security_level

    for name in credentials.BY_KEY["inbox"].names:
        setattr(settings, name, "")
        setattr(settings, f"{name}_SET", False)
    credentials.forget()
    box = FakeMailbox(password=FIRST["INBOX_IMAP_PASSWORD"])
    monkeypatch.setattr(credential_checks, "resolve", lambda host: ["93.184.215.14"])
    monkeypatch.setattr(credential_checks, "pinned_imap", lambda addresses: box.factory())
    security_level.set_initial(security_level.HIGH)
    assert credentials.inbox_step() == credentials.INBOX_FIRST
    return box


def _save_inbox(client, **extra):
    return client.post(
        reverse("keys_service", args=["inbox"]),
        {"check": "keys-confirmed", "action": "save", "confirm": "on", **FIRST, **extra},
    )


def _inbox_changes():
    from core.models import CredentialChange

    with _sys():
        return list(CredentialChange.objects.filter(service="inbox").order_by("pk"))


@pytest.mark.scenario("inbox.first_connection", persona="sysadmin")
def test_the_sysadmins_first_inbox_connection_is_live_at_once_and_the_board_is_told(
    world, as_, effects, no_inbox_yet
):
    from core import credentials

    effects.mark()
    response = _save_inbox(as_("sysadmin"))
    assert response.status_code == 302, response.content.decode()[-3000:]
    (change,) = _inbox_changes()
    assert (change.approvals_needed, change.wait_hours, change.test_ok) == (0, 0, True)
    assert credentials.change_state(change).state == credentials.ACTIVE
    assert credentials.get("INBOX_IMAP_USER") == REPLY
    first = [m for m in effects.emails if "first connection" in m.subject]
    to = {r for m in first for r in (*m.to, *m.bcc)}
    assert {world[k].email for k in P.BOARD} <= to
    assert world["sole_owner"].email not in to and world["manager"].email not in to
    assert all(FIRST["INBOX_IMAP_PASSWORD"] not in all_text(m) for m in effects.emails)
    event = effects.audit("system.credential_saved")[-1]
    assert event.metadata["inbox_step"] == "first" and event.actor_id == world.user("sysadmin").pk
    assert FIRST["INBOX_IMAP_PASSWORD"] not in str(event.metadata)


@pytest.mark.scenario("inbox.first_connection", persona="sysadmin")
def test_after_the_first_connection_a_change_waits_for_a_second_board_member_at_high(
    world, as_, no_inbox_yet
):
    from core import credentials

    assert _save_inbox(as_("sysadmin")).status_code == 302
    no_inbox_yet.folders["Portal"] = {}  # the new folder exists, so the test passes
    response = _save_inbox(as_("sysadmin"), INBOX_IMAP_FOLDER="Portal")
    assert response.status_code == 302, response.content.decode()[-2000:]
    _first, later = _inbox_changes()
    assert later.approvals_needed == 1
    assert credentials.change_state(later).state != credentials.ACTIVE
    assert credentials.get("INBOX_IMAP_FOLDER") == "INBOX"  # the first one still in use


@pytest.mark.scenario("inbox.first_connection")
@pytest.mark.parametrize("who", others("inbox.first_connection", "sysadmin", "anonymous"))
def test_nobody_but_a_sysadmin_makes_the_first_connection(world, as_, effects, no_inbox_yet, who):
    from core import credentials

    assert _save_inbox(as_(who)).status_code == 403
    assert _inbox_changes() == [] and credentials.inbox_step() == credentials.INBOX_FIRST
    assert not effects.audit("system.credential_saved")
    assert no_inbox_yet.logins == 0  # not even the test ran


@pytest.mark.scenario("inbox.first_connection", persona="anonymous")
def test_nobody_signed_in_is_sent_to_sign_in_from_keys_and_connections(world, as_, no_inbox_yet):
    assert to_sign_in(_save_inbox(as_("anonymous")))
    assert _inbox_changes() == []


# --- thread.several_people (0.73.0) -------------------------------------------------------------


def _reply_many(client, req, *, body, people=(), outside="", name="", tick=True):
    data = {"body": body, "people": [p.pk for p in people], "outside": outside}
    if name:
        data["outside_name"] = name
    if tick:
        data["confirm_outside"] = "on"
    return client.post(reverse("thread_reply_many", args=["request", req.pk]), data)


def _outside_code(req, address=OUTSIDE):
    from comms.models import ThreadOutsideCode

    with _sys():
        return ThreadOutsideCode.objects.get(address=address, subject_id=req.pk)


def _participant(world, key, req) -> bool:
    from comms import thread_people

    return thread_people.is_participant("request", req.pk, world.user(key))


@pytest.fixture
def fence(world, inbox_on):
    return request_for(world, "sole_owner", subject="Shared fence (persona)")


@pytest.mark.scenario("thread.several_people")
@pytest.mark.parametrize("who", STAFF_SIDE)
def test_board_and_manager_reply_to_a_neighbor_and_an_outside_contractor(
    world, as_, effects, fence, who
):
    """The neighbor (a portal member) gets the notice and never the text;
    the contractor gets the text by plain email, alone, with their own reply
    code and nobody else's address or the writer's name; the owner gets the
    usual "has replied"; the audit counts, never addresses."""
    from comms.models import ThreadDelivery

    effects.mark()
    response = _reply_many(
        as_(who),
        fence,
        body="The fence crew comes Tuesday Tuesdaycrewmarker.",
        people=[world["two_lots"].person],
        outside=OUTSIDE,
        name="Fence crew",
    )
    assert response.status_code == 302
    (message,) = messages_on(fence)
    assert _participant(world, "two_lots", fence)
    (neighbor,) = effects.emailed("two_lots")
    assert "Tuesdaycrewmarker" not in all_text(neighbor)
    assert reverse("thread_conversation", args=["request", fence.pk]) in neighbor.body
    (outside,) = effects.emailed(OUTSIDE)
    assert "The fence crew comes Tuesday Tuesdaycrewmarker." in outside.body
    assert outside.to == [OUTSIDE] and not outside.cc and not outside.bcc
    text = all_text(outside)
    for address in (world["sole_owner"].email, world["two_lots"].email, world[who].email):
        assert address not in text
    assert world[who].person.display_name not in text
    assert outside.reply_to == [f"board+{_outside_code(fence).code}@{DOMAIN}"]
    (owner,) = effects.emailed("sole_owner")
    assert "has replied to your request" in owner.subject and "Tuesdaycrewmarker" not in all_text(
        owner
    )
    with _sys():
        hows = sorted(ThreadDelivery.objects.filter(message=message).values_list("how", flat=True))
    assert hows == ["email_text", "portal_notice"]
    (event,) = effects.audit("thread.recipients_added")
    assert OUTSIDE not in str(event.metadata) and event.metadata["outside"] == 1


@pytest.mark.scenario("thread.several_people")
@pytest.mark.parametrize("who", ("auditor", "sole_owner"))
def test_the_auditor_and_the_owner_read_the_thread_but_get_403_adding_people(
    world, as_, effects, fence, who
):
    effects.mark()
    response = _reply_many(
        as_(who), fence, body="x", people=[world["two_lots"].person], outside=OUTSIDE
    )
    assert response.status_code == 403
    assert messages_on(fence) == [] and not _participant(world, "two_lots", fence)
    assert not effects.emails and not effects.audit("thread.recipients_added")


@pytest.mark.scenario("thread.several_people")
@pytest.mark.parametrize(
    "who", others("thread.several_people", *STAFF_SIDE, "auditor", "sole_owner", "anonymous")
)
def test_people_off_the_thread_get_404_adding_people(world, as_, effects, fence, who):
    effects.mark()
    response = _reply_many(as_(who), fence, body="x", people=[world["two_lots"].person])
    assert response.status_code == 404
    assert messages_on(fence) == [] and not effects.emails


@pytest.mark.scenario("thread.several_people", persona="two_lots")
def test_an_added_neighbor_reads_and_answers_on_the_conversation_page_only(
    world, as_, effects, fence
):
    _reply_many(
        as_("president"),
        fence,
        body="Can you check the shared fence?",
        people=[world["two_lots"].person],
        tick=False,
    )
    as_("treasurer").post(
        reverse("thread_post", args=["request", fence.pk]),
        {"body": "Internal Boardinternalmarker", "internal": "on"},
    )
    client = as_("two_lots")
    url = reverse("thread_conversation", args=["request", fence.pk])
    html = page(client, url)
    assert "Can you check the shared fence?" in html and "Internal Boardinternalmarker" not in html
    assert client.get(reverse("request_detail", args=[fence.pk])).status_code == 404
    assert client.post(url, {"body": "It leans on my side."}).status_code == 302
    (mine,) = [m for m in messages_on(fence) if m.author_id == world.user("two_lots").pk]
    assert (mine.body, mine.internal, mine.as_board) == ("It leans on my side.", False, False)


@pytest.mark.scenario("thread.several_people", persona="joint_a")
def test_another_owner_not_added_gets_404_on_the_conversation_page(world, as_, fence):
    _reply_many(
        as_("president"),
        fence,
        body="Neighbor added",
        people=[world["two_lots"].person],
        tick=False,
    )
    url = reverse("thread_conversation", args=["request", fence.pk])
    assert as_("joint_a").get(url).status_code == 404
    assert as_("joint_a").post(url, {"body": "Me too"}).status_code == 404
    assert not [m for m in messages_on(fence) if m.author_id == world.user("joint_a").pk]


@pytest.mark.scenario("thread.several_people", persona="sole_owner")
def test_the_items_own_owner_is_sent_from_the_conversation_page_to_the_item(world, as_, fence):
    response = as_("sole_owner").get(reverse("thread_conversation", args=["request", fence.pk]))
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("request_detail", args=[fence.pk]))


@pytest.mark.scenario("thread.several_people")
@pytest.mark.parametrize("who", P.BOARD)
def test_a_board_member_never_adds_people_on_their_own_request(world, as_, effects, inbox_on, who):
    """D65: their own home's request; another board member may."""
    req = request_for(world, who)
    _reply_many(
        as_(who), req, body="Adding a neighbor", people=[world["two_lots"].person], tick=False
    )
    assert not _participant(world, "two_lots", req) and messages_on(req) == []
    other = "secretary" if who != "secretary" else "treasurer"
    _reply_many(
        as_(other), req, body="Adding a neighbor", people=[world["two_lots"].person], tick=False
    )
    assert _participant(world, "two_lots", req)


@pytest.mark.scenario("thread.several_people", persona="president")
def test_an_outside_reply_lands_marked_from_outside_with_the_board_given_name(world, as_, fence):
    _reply_many(as_("president"), fence, body="Crew Tuesday?", outside=OUTSIDE, name="Fence crew")
    code = _outside_code(fence)
    read_mailbox(raw(sender=OUTSIDE, to=f"board+{code.code}@{DOMAIN}", body="Tuesday at 9 works."))
    email = latest_email()
    assert email.thread_message_id and email.outside_code_id == code.pk
    owner_page = page(as_("sole_owner"), reverse("request_detail", args=[fence.pk]))
    assert "Fence crew" in owner_page and "From outside" in owner_page and OUTSIDE not in owner_page
    assert OUTSIDE in page(as_("president"), reverse("request_detail", args=[fence.pk]))


@pytest.mark.scenario("thread.several_people", persona="president")
def test_an_outside_code_from_another_address_is_held_and_a_revoked_one_lands_nowhere(
    world, as_, effects, fence
):
    from comms.models import InboxHold

    _reply_many(as_("president"), fence, body="Crew Tuesday?", outside=OUTSIDE, name="Fence crew")
    code = _outside_code(fence)
    read_mailbox(raw(sender="someone@survey.example", to=f"board+{code.code}@{DOMAIN}"))
    assert latest_email().hold == InboxHold.UNKNOWN_SENDER
    as_("president").post(reverse("thread_outside_revoke", args=["request", fence.pk, code.pk]))
    assert effects.audit("thread.outside_revoked")
    read_mailbox(raw(sender=OUTSIDE, to=f"board+{code.code}@{DOMAIN}", body="Still there?"))
    assert latest_email().hold == InboxHold.NO_MATCH
    effects.mark()
    as_("sole_owner").post(reverse("thread_post", args=["request", fence.pk]), {"body": "After"})
    assert not effects.emailed(OUTSIDE)
    assert len(messages_on(fence)) == 2  # the board's message and the owner's; no outside one


@pytest.mark.scenario("thread.several_people", persona="president")
def test_a_board_member_turns_anonymous_mode_on_and_homeowners_see_another_homeowner(
    world, as_, effects, fence
):
    from comms import thread_anonymity

    _reply_many(
        as_("president"),
        fence,
        body="Neighbor added",
        people=[world["two_lots"].person],
        outside=OUTSIDE,
        name="Fence crew",
    )
    as_("two_lots").post(
        reverse("thread_conversation", args=["request", fence.pk]), {"body": "My side"}
    )
    neighbor = world["two_lots"].person.display_name
    owner = world["sole_owner"].person.display_name
    assert neighbor in page(as_("sole_owner"), reverse("request_detail", args=[fence.pk]))
    as_("president").post(reverse("thread_anonymous", args=["request", fence.pk]), {"action": "on"})
    assert thread_anonymity.is_on("request", fence.pk)
    (event,) = effects.audit("thread.anonymous_on")
    assert set(event.metadata) == {"kind", "object_id", "row_id"}
    owner_page = page(as_("sole_owner"), reverse("request_detail", args=[fence.pk]))
    assert neighbor not in owner_page and "Another Homeowner" in owner_page
    conversation = page(as_("two_lots"), reverse("thread_conversation", args=["request", fence.pk]))
    assert owner not in conversation
    assert neighbor in page(as_("treasurer"), reverse("request_detail", args=[fence.pk]))
    effects.mark()
    as_("sole_owner").post(
        reverse("thread_post", args=["request", fence.pk]), {"body": "Again Againoutsidemarker"}
    )
    (m,) = effects.emailed(OUTSIDE)
    assert owner not in all_text(m) and neighbor not in all_text(m)
    assert m.body.startswith("Another Homeowner wrote:")


@pytest.mark.scenario("thread.several_people")
@pytest.mark.parametrize("who", ("manager", "auditor", "sole_owner"))
def test_only_the_board_switches_anonymous_mode_others_get_403(world, as_, effects, fence, who):
    from comms import thread_anonymity

    response = as_(who).post(
        reverse("thread_anonymous", args=["request", fence.pk]), {"action": "on"}
    )
    assert response.status_code == 403
    assert not thread_anonymity.is_on("request", fence.pk)
    assert not effects.audit("thread.anonymous_on")


@pytest.mark.scenario("thread.several_people", persona="anonymous")
def test_nobody_signed_in_is_sent_to_sign_in_from_the_thread_people_pages(world, as_, fence):
    client = as_("anonymous")
    assert to_sign_in(_reply_many(client, fence, body="x", outside=OUTSIDE))
    assert to_sign_in(client.get(reverse("thread_conversation", args=["request", fence.pk])))
    assert messages_on(fence) == []


# --- Paper mail through a print-and-mail service -----------------------------------------------


def _service_ready(world, settings, monkeypatch, *, feature: bool = True) -> dict:
    """The print-and-mail service's keys (PostGrid in test mode; a fake that
    reaches no network), a town line on every persona home (in the database
    only: the shared world objects are never changed), the letterhead and a
    postage expense line; ``feature`` also switches the service on."""
    from comms import postgrid
    from comms.tests.test_print_mail import FakePostGrid
    from community.models import CommunityProfile, Lot
    from core import features
    from core.policy import SYSTEM
    from operations import services as ops

    settings.POSTGRID_API_KEY = POSTGRID_TEST_KEY
    fake = FakePostGrid()
    monkeypatch.setattr(postgrid, "transport", fake)
    if feature:
        features.set_feature("print_mail_service", True, actor=SYSTEM)
    profile = CommunityProfile.get()
    profile.legal_name = "Oak Creek Farms Persona HOA (fictional)"
    profile.letterhead = "Oak Creek Farms Persona HOA (fictional)\n9 Office Park\nAnytown, PA 19380"
    profile.save()
    with _sys():
        for lot in Lot.objects.all():
            Lot.objects.filter(pk=lot.pk).update(
                street_address=f"{lot.number} Persona Lane\n{TOWN}"
            )
    postage = ops.save_category(
        code="5350", name="Postage and printing (persona)", actor=world.user("treasurer")
    )
    return {"fake": fake, "postage": postage}


@pytest.fixture
def service(world, settings, monkeypatch):
    return _service_ready(world, settings, monkeypatch)


def _letter_to_paper_homes(world, subject="Pool opening (persona)"):
    """Set-up: a plain letter to the homes that get paper (D44; the service
    Paper mail → New mailing calls), written by the secretary."""
    from comms import papermail

    return papermail.create_mailing(
        actor=world.user("secretary"),
        defaults=papermail.source_defaults(),
        subject=subject,
        body="Dear {owner_names},\n\nThe pool opens Saturday.",
        everyone=False,
        lot_id=None,
    )


def _sends(mailing):
    from comms.models import ServiceSend

    with _sys():
        return list(ServiceSend.objects.filter(mailing=mailing))


def _press(client, mailing, service, **extra):
    return client.post(
        reverse("paper_mail_send", args=[mailing.pk]), {"category": service["postage"].pk, **extra}
    )


def _run_worker(mailing):
    """The background worker's send (the request only queues it; no page)."""
    from comms.tests.worker import run_sends

    return run_sends(mailing)


def _sent_pdfs(fake) -> list[bytes]:
    out = []
    for call in fake.letters():
        body = call["data"]
        start = body.index(b"%PDF")
        out.append(body[start : body.index(b"%%EOF", start) + 5])
    return out


def _sent_to(fake) -> list[str]:
    """Where each letter goes, as PostGrid is told: the letter's own file has no
    address where it prints them. The contacts asked for just before a letter
    are its recipient, then the sender."""
    calls = [c for c in fake.calls if c["method"] == "POST"]
    return [
        " ".join(json.loads(calls[n - 2]["data"]).values())
        for n, call in enumerate(calls)
        if call["url"].endswith("/letters")
    ]


def _paper_people(mailing) -> set[int]:
    return {pid for g in mailing.groups for pid in g.get("people", [])}


SENDERS = (*P.BOARD, "manager")


@pytest.mark.scenario("paper.service_send")
@pytest.mark.parametrize("who", SENDERS)
def test_board_and_manager_send_a_mailing_through_the_service_on_the_worker(
    world, as_, effects, service, who
):
    """Send queues the letters (nothing goes in the request), the page
    follows them, the worker sends each letter once and the audit has counts
    and ids only."""
    from comms.models import ProviderMailing

    mailing = _letter_to_paper_homes(world)
    client = as_(who)
    response = _press(client, mailing, service)
    assert response.status_code == 302 and response["Location"].endswith("#service")
    assert service["fake"].letters() == []
    (send,) = _sends(mailing)
    assert (send.provider, send.letters_total) == ("postgrid", mailing.letters_count)
    html = page(client, reverse("paper_mail_detail", args=[mailing.pk]))
    assert 'data-state="queued"' in html and "Waiting for the background worker" in html
    (queued,) = effects.audit("mailing.service_queued")
    assert queued.actor_id == world.user(who).pk
    assert _run_worker(mailing)["state"] == "finished"
    assert len(service["fake"].letters()) == mailing.letters_count
    html = page(client, reverse("paper_mail_detail", args=[mailing.pk]))
    assert 'data-state="finished"' in html and f"accepted {mailing.letters_count} piece(s)" in html
    with _sys():
        assert ProviderMailing.objects.filter(mailing=mailing, live=False).count() == 1
    (sent,) = effects.audit("mailing.service_sent")
    assert sent.metadata["provider"] == "postgrid" and "Persona Lane" not in str(sent.metadata)


@pytest.mark.scenario("paper.service_send", persona="treasurer")
def test_a_second_press_or_another_board_member_never_sends_twice(world, as_, service):
    mailing = _letter_to_paper_homes(world)
    _press(as_("president"), mailing, service)
    _press(as_("president"), mailing, service)
    _press(as_("treasurer"), mailing, service)
    assert len(_sends(mailing)) == 1
    _run_worker(mailing)
    _run_worker(mailing)
    assert len(service["fake"].letters()) == mailing.letters_count


@pytest.mark.scenario("paper.service_send")
@pytest.mark.parametrize(
    "who",
    others("paper.service_send", *SENDERS, "anonymous", "paper_no_login", "sole_no_login"),
)
def test_everyone_else_gets_403_sending_or_following_a_mailing(world, as_, effects, service, who):
    mailing = _letter_to_paper_homes(world)
    client = as_(who)
    assert _press(client, mailing, service).status_code == 403
    assert client.get(reverse("paper_mail_send_status", args=[mailing.pk])).status_code == 403
    assert client.get(reverse("paper_mail_detail", args=[mailing.pk])).status_code == 403
    assert client.get(reverse("paper_mail_letters", args=[mailing.pk])).status_code == 403
    assert _sends(mailing) == [] and service["fake"].letters() == []
    assert not effects.audit("mailing.service_queued")


@pytest.mark.scenario("paper.service_send", persona="anonymous")
def test_nobody_signed_in_is_sent_to_sign_in_from_paper_mail(world, as_, service):
    mailing = _letter_to_paper_homes(world)
    assert to_sign_in(_press(as_("anonymous"), mailing, service))
    assert to_sign_in(as_("anonymous").get(reverse("paper_mail_letters", args=[mailing.pk])))
    assert _sends(mailing) == []


@pytest.mark.scenario("paper.service_send")
@pytest.mark.parametrize("who", ("paper_owner", "paper_no_login", "sole_no_login", "sole_owner"))
def test_the_service_gets_one_letter_per_paper_home_and_none_for_email_homes(
    world, as_, service, who
):
    """D44: the paper owner and owners without a login get the letter, named
    on it with their home's address; an owner on email notices gets none."""
    mailing = _letter_to_paper_homes(world)
    _press(as_("president"), mailing, service)
    _run_worker(mailing)
    on_paper = world[who].person.pk in _paper_people(mailing)
    assert on_paper is (who != "sole_owner"), who
    lot = world.lots["demo_join"] if who == "sole_no_login" else world[who].lot
    first_line = street(lot).splitlines()[0]
    texts = [" ".join(pdf_pages(pdf)) for pdf in _sent_pdfs(service["fake"])]
    going = zip(_sent_to(service["fake"]), texts, strict=True)
    mine = [text for to, text in going if first_line in to]
    assert len(mine) == (1 if on_paper else 0), (who, len(mine))
    if on_paper:
        assert "The pool opens Saturday." in mine[0]
        assert world[who].person.display_name.split(" [")[0] in mine[0]


@pytest.mark.scenario("paper.service_send")
@pytest.mark.parametrize("who", ("treasurer", "president"))
def test_a_delinquency_notice_on_ones_own_home_is_refused_to_send(
    world, as_, effects, service, who
):
    """D65: the treasurer's home's notice is the president's to send."""
    from comms.services import paper_copy_of_case_letter
    from ledger import services as ledger
    from ledger.models import CollectionLetter, LetterKind

    lot = world["treasurer"].lot
    # Set-up: a collection case and its first letter (the Collections page's services).
    case = ledger.open_case(lot=lot, notes="Persona own home", actor=world.user("president"))
    with _sys():
        letter = CollectionLetter.objects.create(
            case=case,
            kind=LetterKind.FIRST,
            amount_cents=25_000,
            generated_by=world.user("president"),
        )
    mailing = paper_copy_of_case_letter(letter, actor=world.user("president"))
    _press(as_(who), mailing, service)
    sent = len(_sends(mailing)) == 1
    assert sent is (who == "president"), who
    if who == "treasurer":
        assert service["fake"].letters() == []


# --- paper.enclosures -----------------------------------------------------------------------------


def _arrears_notice(world):
    """Set-up: the arrears owner's first delinquency notice and its paper
    copy, as Collections → Letters makes them."""
    from comms.services import paper_copy_of_case_letter
    from ledger.models import CollectionCase, CollectionLetter, LetterKind

    with _sys():
        case = CollectionCase.objects.filter(lot=world["arrears_owner"].lot).latest("pk")
        letter = CollectionLetter.objects.create(
            case=case,
            kind=LetterKind.FIRST,
            amount_cents=77_500,
            generated_by=world.user("treasurer"),
        )
    return paper_copy_of_case_letter(letter, actor=world.user("treasurer"))


@pytest.fixture
def online(world, settings):
    from core.models import FeatureSetting

    settings.PAYMENTS_PROVIDER = "stripe"
    settings.STRIPE_SECRET_KEY = "rk_test_" + "K" * 24
    settings.DEPLOYMENT_STAGE = "poc"
    FeatureSetting.objects.update_or_create(key="online_payments", defaults={"enabled": True})


def _accept_checks(value):
    from community import services as community
    from core.policy import SYSTEM

    community.set_rule(
        key="payments.accept_checks",
        value=value,
        citation="Board resolution (persona)",
        actor=SYSTEM,
    )


@pytest.mark.scenario("paper.enclosures")
@pytest.mark.parametrize("who", ("treasurer", "president"))
def test_a_delinquency_notice_prints_with_its_statement_and_leads_with_paying_online(
    world, as_, service, online, who
):
    """The letters PDF from the mailing's page: the notice, then the home's
    account statement; paying online first, "Paying by check?" last while
    checks are accepted; no Prefer-email box on a collection notice."""
    from core import pdf

    _accept_checks("yes")
    mailing = _arrears_notice(world)
    response = as_(who).get(reverse("paper_mail_letters", args=[mailing.pk]))
    assert response.status_code == 200 and response["Content-Type"].startswith("application/pdf")
    pages = pdf_pages(response.content)
    text = " ".join(pages)
    assert len(pages) >= 2 and "Account statement" in " ".join(pages[1:])
    assert street(world["arrears_owner"].lot).splitlines()[0] in pages[0]
    assert text.index("quickest way to pay") < text.index("Paying by check?")
    assert pdf.PE_TITLE not in text
    assert 'data-testid="paper-enclosure"' in page(
        as_(who), reverse("paper_mail_detail", args=[mailing.pk])
    )


@pytest.mark.scenario("paper.enclosures", persona="treasurer")
def test_with_checks_not_accepted_the_notice_never_mentions_a_check(world, as_, service, online):
    _accept_checks("no")
    mailing = _arrears_notice(world)
    text = " ".join(
        pdf_pages(as_("treasurer").get(reverse("paper_mail_letters", args=[mailing.pk])).content)
    )
    assert "quickest way to pay" in text and "Paying by check" not in text


@pytest.mark.scenario("paper.enclosures", persona="president")
def test_the_service_prints_the_notice_with_its_statement_costed_by_its_pages(
    world, as_, service, online
):
    from comms.models import ProviderPiece

    _accept_checks("no")
    mailing = _arrears_notice(world)
    _press(as_("president"), mailing, service)
    _run_worker(mailing)
    (sent,) = _sent_pdfs(service["fake"])
    pages = pdf_pages(sent)
    assert len(pages) >= 2 and "quickest way to pay" in " ".join(pages)
    with _sys():
        (piece,) = ProviderPiece.objects.filter(provider_mailing__mailing=mailing)
    assert piece.pages == len(pages)


@pytest.mark.scenario("paper.enclosures")
@pytest.mark.parametrize("who", ("arrears_owner", "sole_owner"))
def test_owners_get_403_on_a_notices_mailing_and_its_letters(world, as_, effects, service, who):
    mailing = _arrears_notice(world)
    effects.mark()
    for url in (
        reverse("paper_mail_detail", args=[mailing.pk]),
        reverse("paper_mail_letters", args=[mailing.pk]),
    ):
        response = as_(who).get(url)
        assert response.status_code == 403 and b"%PDF" not in response.content
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("paper.enclosures", persona="president")
def test_a_text_only_service_refuses_a_notice_that_travels_with_its_statement(
    world, as_, effects, service
):
    """DocuPost prints from text only: the Send is refused in plain words,
    nothing is queued, sent or charged."""
    from community import services as community

    community.set_rule(key="print_mail.provider", value="docupost", actor=world.user("president"))
    mailing = _arrears_notice(world)
    response = _press(as_("president"), mailing, service)
    assert response.status_code == 302
    assert _sends(mailing) == [] and service["fake"].letters() == []
    assert not effects.audit("mailing.service_queued")


# --- paper.partial ------------------------------------------------------------------------------


@pytest.fixture
def unreadable(world, service):
    """The paper owner's home has no town line: the service cannot read it."""
    from community.models import Lot

    lot = world["paper_owner"].lot
    with _sys():
        Lot.objects.filter(pk=lot.pk).update(street_address=f"{lot.number} Makebelieve Creek Drive")
    return lot


def _statement_batch(world):
    """Set-up: the opening statements on paper (the opening run's service)."""
    from comms import paper_statements
    from community import services as community

    with _sys():
        groups = community.paper_mail_groups(everyone=True)
    return paper_statements.prepare_opening(
        groups, opening_on=timezone.localdate(), actor=world.user("president")
    )


@pytest.mark.scenario("paper.partial")
@pytest.mark.parametrize("who", ("president", "manager"))
def test_a_statement_batch_goes_in_part_and_lists_the_letter_it_could_not_read(
    world, as_, effects, service, unreadable, who
):
    from comms import print_mail

    mailing = _statement_batch(world)
    plan = print_mail.plan(mailing)
    assert len(plan.skipped) == 1 and plan.partial_ok
    _press(as_(who), mailing, service)
    _run_worker(mailing)
    assert len(service["fake"].letters()) == plan.letters - 1
    html = page(as_(who), reverse("paper_mail_detail", args=[mailing.pk]))
    assert "Makebelieve Creek Drive" in html
    skipped = as_(who).get(reverse("paper_mail_letters", args=[mailing.pk]), {"skipped": "1"})
    assert skipped.status_code == 200 and "Makebelieve Creek Drive" in " ".join(
        pdf_pages(skipped.content)
    )
    (event,) = effects.audit("mailing.service_sent")
    assert event.metadata["skipped"] and "Makebelieve" not in str(event.metadata)


@pytest.mark.scenario("paper.partial")
@pytest.mark.parametrize("who", ("paper_owner", "auditor"))
def test_owners_and_the_auditor_get_403_printing_the_letters_not_sent(
    world, as_, effects, service, unreadable, who
):
    mailing = _statement_batch(world)
    _press(as_("president"), mailing, service)
    _run_worker(mailing)
    effects.mark()
    response = as_(who).get(reverse("paper_mail_letters", args=[mailing.pk]), {"skipped": "1"})
    assert response.status_code == 403 and b"%PDF" not in response.content
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("paper.partial", persona="secretary")
def test_a_notice_every_owner_must_get_is_never_sent_in_part(
    world, as_, effects, service, unreadable
):
    from comms import print_mail

    mailing = _letter_to_paper_homes(world, subject="A letter to every owner (persona)")
    plan = print_mail.plan(mailing)
    assert plan.skipped and not plan.partial_ok
    _press(as_("secretary"), mailing, service)
    assert _sends(mailing) == [] and service["fake"].letters() == []
    assert not effects.audit("mailing.service_queued")


# --- paper.click2mail ----------------------------------------------------------------------------


@pytest.fixture
def click2mail_on(world, service, settings, monkeypatch):
    from comms import click2mail
    from comms.tests.test_print_mail_click2mail import FakeClick2Mail
    from community import services as community

    settings.CLICK2MAIL_ENVIRONMENT = "staging"
    settings.CLICK2MAIL_USERNAME = "persona-test@example.test"
    settings.CLICK2MAIL_PASSWORD = "TESTONLY-" + "persona-c2m"  # nosec B105 - fictional
    fake = FakeClick2Mail()
    monkeypatch.setattr(click2mail, "transport", fake)
    community.set_rule(key="print_mail.provider", value="click2mail", actor=world.user("president"))
    return fake


@pytest.mark.scenario("paper.click2mail")
@pytest.mark.parametrize("who", P.BOARD)
def test_a_board_member_chooses_click2mail_on_the_comparison_page(
    world, as_, effects, service, who
):
    from comms import print_mail

    url = reverse("print_mail_choice")
    html = page(as_(who), url)
    assert 'data-testid="print-mail-choice-click2mail"' in html
    assert as_(who).post(url, {"provider": "click2mail"}).status_code == 302
    assert print_mail.provider() == "click2mail"
    (event,) = effects.audit("mailing.service_chosen")
    assert event.metadata == {"provider": "click2mail"} and event.actor_id == world.user(who).pk


@pytest.mark.scenario("paper.click2mail")
@pytest.mark.parametrize("who", ("manager", "auditor"))
def test_the_manager_and_auditor_read_the_comparison_but_get_403_choosing(
    world, as_, effects, service, who
):
    from comms import print_mail

    assert page(as_(who), reverse("print_mail_choice"))
    assert (
        as_(who).post(reverse("print_mail_choice"), {"provider": "click2mail"}).status_code == 403
    )
    assert print_mail.provider() != "click2mail" and not effects.audit("mailing.service_chosen")


@pytest.mark.scenario("paper.click2mail")
@pytest.mark.parametrize(
    "who", others("paper.click2mail", *P.BOARD, "manager", "auditor", "anonymous")
)
def test_everyone_else_gets_404_on_the_comparison_page(world, as_, effects, service, who):
    from comms import print_mail

    assert as_(who).get(reverse("print_mail_choice")).status_code == 404
    assert (
        as_(who).post(reverse("print_mail_choice"), {"provider": "click2mail"}).status_code == 404
    )
    assert print_mail.provider() != "click2mail" and not effects.audit("mailing.service_chosen")


@pytest.mark.scenario("paper.click2mail")
@pytest.mark.parametrize("who", ("president", "manager"))
def test_click2mail_staging_sends_and_closes_the_mailing_without_an_invoice(
    world, as_, service, click2mail_on, who
):
    from comms.models import MailingEvent
    from operations.models import Invoice

    mailing = _arrears_notice(world)
    html = page(as_(who), reverse("paper_mail_detail", args=[mailing.pk]))
    assert (
        "Send through the mail service (Click2Mail)" in html and "Send through Click2Mail" in html
    )
    _press(as_(who), mailing, service)
    _run_worker(mailing)
    assert len(click2mail_on.submitted()) == 1
    assert {c["host"] for c in click2mail_on.calls} == {"stage-rest.click2mail.com"}
    with _sys():
        assert MailingEvent.objects.get(mailing=mailing).kind == "discarded"
        assert not Invoice.objects.filter(vendor__name="Click2Mail").exists()
    assert "staging site accepted 1 piece(s)" in page(
        as_(who), reverse("paper_mail_detail", args=[mailing.pk])
    )


C2M_FORM = {
    "check": "keys-confirmed",
    "action": "test",
    "CLICK2MAIL_ENVIRONMENT": "staging",
    "CLICK2MAIL_USERNAME": "persona-test@example.test",
    "CLICK2MAIL_PASSWORD": "TESTONLY-" + "persona-c2m",
    "confirm": "on",
}


@pytest.mark.scenario("paper.click2mail", persona="sysadmin")
def test_the_sysadmin_tests_the_click2mail_login_with_a_credit_read_that_mails_nothing(
    world, as_, service, click2mail_on
):
    from core.models import CredentialChange

    response = as_("sysadmin").post(reverse("keys_service", args=["click2mail"]), C2M_FORM)
    assert response.status_code == 200 and "Test passed" in response.content.decode()
    assert [c["path"] for c in click2mail_on.calls] == ["account/credit"]
    with _sys():
        assert not CredentialChange.objects.exists()  # a test saves nothing


@pytest.mark.scenario("paper.click2mail")
@pytest.mark.parametrize("who", ("president", "manager", "auditor", "sole_owner"))
def test_nobody_but_a_sysadmin_enters_or_tests_the_click2mail_login(
    world, as_, service, click2mail_on, who
):
    from core.models import CredentialChange

    assert as_(who).post(reverse("keys_service", args=["click2mail"]), C2M_FORM).status_code == 403
    assert click2mail_on.calls == []
    with _sys():
        assert not CredentialChange.objects.exists()


@pytest.mark.scenario("paper.click2mail", persona="anonymous")
def test_nobody_signed_in_is_sent_to_sign_in_from_the_print_and_mail_choice(world, as_, service):
    assert to_sign_in(as_("anonymous").get(reverse("print_mail_choice")))


# --- paper.prefer_email -------------------------------------------------------------------------


@pytest.mark.scenario("paper.prefer_email")
@pytest.mark.parametrize("who", ("paper_owner", "paper_no_login", "sole_no_login"))
def test_a_letter_to_a_paper_home_carries_the_prefer_email_box_on_its_first_page(
    world, as_, service, who
):
    """From the mailing's letters PDF: the box's title and the portal's own
    host + /email, on the first page of that home's (one-page) letter, below
    its signature (owner request, 0.90.0)."""
    from django.conf import settings

    from core import pdf

    mailing = _letter_to_paper_homes(world)
    response = as_("secretary").get(reverse("paper_mail_letters", args=[mailing.pk]))
    assert response.status_code == 200
    lot = world.lots["demo_join"] if who == "sole_no_login" else world[who].lot
    first_line = street(lot).splitlines()[0]
    pages = pdf_pages(response.content)
    (first,) = [p for p in pages if first_line in p and "Dear" in p]
    host = settings.PORTAL_BASE_URL.split("://", 1)[-1].removeprefix("www.").rstrip("/")
    assert pdf.PE_TITLE in first and f"{host}/email" in first
    assert first.index("Sincerely,") < first.index(pdf.PE_TITLE)


@pytest.mark.scenario("paper.prefer_email", persona="arrears_owner")
def test_a_collection_notice_to_the_arrears_owner_has_no_prefer_email_box(world, as_, service):
    from core import pdf

    mailing = _arrears_notice(world)
    response = as_("treasurer").get(reverse("paper_mail_letters", args=[mailing.pk]))
    assert pdf.PE_TITLE not in " ".join(pdf_pages(response.content))


@pytest.mark.scenario("paper.prefer_email", persona="paper_owner")
def test_the_paper_owner_follows_the_short_link_and_chooses_email_in_one_click(world, as_, effects):
    from community.models import ContactProfile
    from community.services import owner_notice_recipients

    client = as_("paper_owner")
    response = client.get("/email")
    assert response.status_code == 302
    assert response["Location"] == reverse("my_profile") + "?from=letter#notices"
    html = page(client, reverse("my_profile"), {"from": "letter"})
    assert (
        'data-testid="prefer-email"' in html
        and "Yes, email me notices, statements and letters" in html
    )
    assert html.index('data-testid="prefer-email"') < html.index('id="notices"')
    assert (
        client.post(reverse("my_profile"), {"section": "notices", "choice": "email"}).status_code
        == 302
    )
    with _sys():
        profile = ContactProfile.objects.get(person=world["paper_owner"].person)
        emails, paper = owner_notice_recipients()
    assert profile.electronic_notice_consent is True and profile.consent_changed_at is not None
    assert world["paper_owner"].email in emails and world["paper_owner"].person not in paper


@pytest.mark.scenario("paper.prefer_email", persona="sole_owner")
def test_an_owner_already_on_email_is_told_so_by_the_short_link(world, as_):
    as_("sole_owner").get("/email")
    html = page(as_("sole_owner"), reverse("my_profile"), {"from": "letter"})
    assert "You already get official notices, statements and letters by email" in html


@pytest.mark.scenario("paper.prefer_email")
@pytest.mark.parametrize("who", ("tenant", "manager"))
def test_a_non_owner_arriving_by_the_short_link_is_told_notices_go_to_owners(world, as_, who):
    from community.services import owner_notice_recipients

    response = as_(who).get("/email")
    assert response["Location"] == reverse("my_profile") + "?from=letter#notices"
    html = page(as_(who), reverse("my_profile"), {"from": "letter"})
    assert "Official notices go to the owners on the deed" in html
    assert "Yes, email me notices, statements and letters" not in html
    with _sys():
        emails, _paper = owner_notice_recipients()
    assert world[who].email not in emails


@pytest.mark.scenario("paper.prefer_email", persona="anonymous")
def test_signed_out_the_short_link_goes_to_sign_in_and_back_showing_nothing(world, as_):
    response = as_("anonymous").get("/email")
    assert to_sign_in(response) and not response.content
    assert "next=/email" in response["Location"].replace("%2F", "/")
    html = page(as_("anonymous"), reverse("account_login"), {"next": "/email"})
    assert 'data-testid="prefer-email-signin"' in html


# --- transfer.seller_notice ---------------------------------------------------------------------


def _transfer(client, lot, *, forward="", choices=None):
    """Transfer to new owner through its three pages and Confirm with the
    review's own ticks (``choices`` changes them), as a board member whose
    sign-in is the fresh check keeping a forwarding address asks for."""
    from unittest import mock

    today = timezone.localdate().isoformat()
    r = client.post(
        reverse("lot_transfer_sale", args=[lot.pk]),
        {"transfer_date": today, "kind": "sale", "contribution_method": "charge"},
    )
    assert r.status_code == 302 and r["Location"] == reverse("lot_transfer_owners", args=[lot.pk])
    client.post(
        reverse("lot_transfer_owners", args=[lot.pk]),
        {
            "action": "add_new",
            "display_name": "Avery Buyer (persona)",
            "email": "avery.buyer@persona.example.com",
        },
    )
    client.post(reverse("lot_transfer_owners", args=[lot.pk]), {"action": "continue"})
    review = client.get(reverse("lot_transfer_review", args=[lot.pk]))
    assert review.status_code == 200
    post = {"action": "confirm", "confirm_token": review.context["confirm_token"], "tell": "1"}
    for seller in review.context["plan"]["sellers"]:
        pid = seller["person"].pk
        ticks = {k: seller[k] for k in ("email", "post", "skip")}
        ticks.update((choices or {}).get(pid) or {})
        for key, on in ticks.items():
            if on:
                post[f"{key}_{pid}"] = "1"
        post[f"forward_{pid}"] = seller["forwarding"] or (forward if ticks["post"] else "")
    with (
        mock.patch("accounts.tasks.send_invitation.defer"),
        mock.patch("community.tasks.notify_board.defer"),
        mock.patch("community.tasks.send_queued_transfer_invitations.configure"),
    ):
        response = client.post(reverse("lot_transfer_review", args=[lot.pk]), post)
    return review.content.decode(), response


def _notices_to(effects, key):
    return [m for m in effects.emailed(key) if "transfer of your home is recorded" in m.subject]


def _sold(world, key, lot) -> bool:
    from community.models import Ownership

    with _sys():
        return Ownership.objects.filter(
            person=world[key].person, lot=lot, end_date__isnull=False
        ).exists()


@pytest.mark.scenario("transfer.seller_notice")
@pytest.mark.parametrize("seller", ("sole_owner", "two_lots"))
def test_a_seller_on_email_notices_is_emailed_with_the_settlement_statement_attached(
    world, as_, effects, seller
):
    lot = world[seller].lot
    effects.mark()
    review, response = _transfer(as_("president"), lot)
    assert response["Location"] == reverse("lot_transfer_done", args=[lot.pk])
    assert f"Don't tell {world[seller].person.display_name}" in review
    assert _sold(world, seller, lot)
    (notice,) = _notices_to(effects, seller)
    assert notice.to == [world[seller].email]
    name, data, mimetype = notice.attachments[0]
    assert (name, mimetype) == ("settlement-statement.pdf", "application/pdf")
    assert "Settlement statement" in " ".join(pdf_pages(data))
    assert street(lot).splitlines()[0] in notice.body
    assert not effects.letters_for(seller)
    told = effects.audit("transfer_flow.sellers_told")[-1].metadata
    assert told["email"] == str(world[seller].person.pk) and "paper" not in told
    assert street(lot) not in str(told) and world[seller].email not in str(told)
    for key in ("tenant", "joint_a", "buyer"):
        assert not _notices_to(effects, key), key


@pytest.mark.scenario("transfer.seller_notice", persona="paper_owner")
def test_a_seller_on_paper_gets_a_letter_with_the_statement_at_the_forwarding_address(
    world, as_, effects
):
    """Post is ticked without notice consent: one mailing to the typed
    forwarding address, the settlement statement as the letter's following
    pages, the address in the window on the first page only; the address is
    kept as their mailing address for later post."""
    from comms import papermail
    from community import services as community

    lot = world["paper_owner"].lot
    _review, response = _transfer(as_("president"), lot, forward=FORWARD)
    assert response["Location"] == reverse("lot_transfer_done", args=[lot.pk])
    (mailing,) = effects.letters_for("paper_owner")
    assert mailing.groups == [
        {"lot": lot.pk, "people": [world["paper_owner"].person.pk], "address": FORWARD}
    ]
    assert mailing.shared_values["enclosure"]["kind"] == "transfer_settlement"
    letters = as_("president").get(reverse("paper_mail_letters", args=[mailing.pk]))
    pages = pdf_pages(letters.content)
    assert "5 New Place" in pages[0] and "Settlement statement" in " ".join(pages[1:])
    assert all("5 New Place" not in p for p in pages[1:])
    assert papermail.letters(mailing)[0]["address"] == FORWARD
    with _sys():
        address, source = community.postal_address(world["paper_owner"].person)
    assert "5 New Place" in address and source == "structured"
    told = effects.audit("transfer_flow.sellers_told")[-1].metadata
    assert told["paper"] == str(world["paper_owner"].person.pk)


@pytest.mark.scenario("transfer.seller_notice", persona="paper_owner")
def test_post_with_a_forwarding_address_that_is_not_a_us_address_is_refused_and_nothing_recorded(
    world, as_, effects
):
    lot = world["paper_owner"].lot
    _review, response = _transfer(
        as_("president"), lot, forward="10 Rue Imaginaire\nSomewhere far away"
    )
    assert response["Location"] == reverse("lot_transfer_review", args=[lot.pk])
    assert not _sold(world, "paper_owner", lot)
    assert not effects.letters_for("paper_owner") and not effects.audit(
        "transfer_flow.sellers_told"
    )


@pytest.mark.scenario("transfer.seller_notice", persona="paper_owner")
def test_post_to_the_sold_home_itself_is_refused(world, as_, effects, service):
    lot = world["paper_owner"].lot
    _review, response = _transfer(as_("president"), lot, forward=street(lot))
    assert response["Location"] == reverse("lot_transfer_review", args=[lot.pk])
    assert not _sold(world, "paper_owner", lot) and not effects.letters_for("paper_owner")


@pytest.mark.scenario("transfer.seller_notice", persona="president")
def test_a_board_member_is_sent_back_from_transferring_their_own_home(world, as_):
    lot = world["president"].lot
    response = as_("president").get(reverse("lot_transfer_sale", args=[lot.pk]))
    assert response.status_code == 302 and response["Location"] == reverse(
        "lot_detail", args=[lot.pk]
    )
    assert not _sold(world, "president", lot)


@pytest.mark.scenario("transfer.seller_notice")
@pytest.mark.parametrize("who", others("transfer.seller_notice", *P.BOARD, "anonymous"))
def test_everyone_but_the_board_gets_403_on_transfer_to_new_owner(world, as_, who):
    lot = world["sole_owner"].lot
    for name in ("lot_transfer_sale", "lot_transfer_owners", "lot_transfer_review"):
        assert as_(who).get(reverse(name, args=[lot.pk])).status_code == 403, name
    assert (
        as_(who).post(reverse("lot_transfer_sale", args=[lot.pk]), {"kind": "sale"}).status_code
        == 403
    )
    assert not _sold(world, "sole_owner", lot)


@pytest.mark.scenario("transfer.seller_notice")
@pytest.mark.parametrize("who", P.BOARD)
def test_every_board_member_opens_transfer_to_new_owner_for_another_owners_home(world, as_, who):
    lot = world["sole_owner"].lot
    html = page(as_(who), reverse("lot_transfer_sale", args=[lot.pk]))
    assert 'name="transfer_date"' in html
    assert not _sold(world, "sole_owner", lot)  # nothing is recorded before Confirm


@pytest.mark.scenario("transfer.seller_notice", persona="anonymous")
def test_nobody_signed_in_is_sent_to_sign_in_from_transfer_to_new_owner(world, as_):
    assert to_sign_in(
        as_("anonymous").get(reverse("lot_transfer_sale", args=[world["sole_owner"].lot.pk]))
    )


@pytest.mark.scenario("transfer.seller_notice", persona="paper_owner")
def test_with_the_service_live_the_sellers_letter_goes_first_class_and_is_recorded(
    world, as_, effects, service, settings
):
    from comms.models import ProviderMailing, ProviderPiece

    settings.POSTGRID_API_KEY = POSTGRID_LIVE_KEY
    service["fake"].live = True
    lot = world["paper_owner"].lot
    _transfer(as_("president"), lot, forward=FORWARD)
    (mailing,) = effects.letters_for("paper_owner")
    with _sys():
        sent = ProviderMailing.objects.get(mailing=mailing)
        (piece,) = ProviderPiece.objects.filter(provider_mailing=sent)
    assert (
        sent.live and sent.invoice is not None and sent.invoice.state == "approved"
    )  # D-SEND-AUTHORIZES
    assert piece.mailing_class == "first_class"
    done = page(as_("president"), reverse("lot_transfer_done", args=[lot.pk]))
    assert "sent through PostGrid as a First-Class letter" in done


# --- mail.hold_area (D173 where this area sends) ------------------------------------------------


@pytest.fixture
def production(world, as_, settings):
    """The production stage of the live portal, where the hold applies; the
    personas sign in first."""
    for key in (*P.BOARD, "manager", "sole_owner"):
        as_(key)
    settings.DEPLOYMENT_STAGE = "production"
    settings.ENVIRONMENT = "production"
    settings.SEED_DEMO_ALLOWED = False
    settings.EMAIL_REDIRECT_ALL_TO = ""
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    from comms import mailhold
    from core import request_cache

    request_cache.forget("mailhold.")
    assert mailhold.active()
    return settings


def _held_count():
    from comms.models import HeldMessage

    return HeldMessage.objects.count()


@pytest.mark.scenario("mail.hold_area", persona="president")
def test_while_held_the_boards_reply_email_to_a_board_members_own_request_goes(
    world, as_, effects, production
):
    req = request_for(world, "president")
    effects.mark()
    before = _held_count()
    as_("treasurer").post(reverse("thread_post", args=["request", req.pk]), {"body": "On it."})
    (msg,) = effects.emailed("president")
    assert "has replied to your request" in msg.subject and _held_count() == before


@pytest.mark.scenario("mail.hold_area", persona="president")
def test_while_held_a_live_service_send_is_refused_and_nothing_queued(
    world, as_, effects, service, production
):
    production.POSTGRID_API_KEY = POSTGRID_LIVE_KEY
    service["fake"].live = True
    mailing = _letter_to_paper_homes(world)
    _press(as_("president"), mailing, service)
    assert _sends(mailing) == [] and service["fake"].letters() == []


@pytest.mark.scenario("mail.hold_area", persona="president")
def test_while_held_the_services_test_mode_still_sends(world, as_, service, production):
    mailing = _letter_to_paper_homes(world)
    _press(as_("president"), mailing, service)
    _run_worker(mailing)
    assert len(service["fake"].letters()) == mailing.letters_count


# --- mail.one_owner_area (D174 for paper statements) ---------------------------------------------


def _statement_rules(world, one_owner: bool | None):
    """The board's rules on the Setup guide's Statements and notices step
    (the rule service the governing-rules page calls)."""
    from community import services
    from core.policy import SYSTEM

    for key, value in (
        ("statements.paper_frequency", "monthly"),
        ("statements.paper_every_home", "true"),
    ):
        services.set_rule(key=key, value=value, citation="Board resolution (persona)", actor=SYSTEM)
    if one_owner:  # None: left to the scenario's variant
        services.set_rule(
            key="notices.one_owner_by_email_is_enough",
            value="true",
            citation="Decl. 15.2 (persona)",
            actor=SYSTEM,
        )


def _statement_lots():
    from comms import paper_statements

    period = paper_statements.current()
    with _sys():
        return {g["lot"].pk for g in paper_statements.recipients(period)}, paper_statements.covered(
            period
        )


@pytest.mark.scenario("mail.one_owner_area", persona="paper_no_login")
def test_a_home_with_no_email_owner_keeps_its_paper_statement_under_the_rule(world):
    _statement_rules(world, one_owner=True)
    lots, _covered = _statement_lots()
    assert world["paper_no_login"].lot.pk in lots


# --- paper.statement_period (Send a "Statement for..." period) ----------------------------------


def _statement_sends():
    from ledger.models import StatementSend

    with _sys():
        return list(StatementSend.objects.all())


@pytest.mark.scenario("paper.statement_period")
@pytest.mark.parametrize("who", ("president", "treasurer", "manager"))
def test_board_and_manager_send_a_years_statement_by_email_from_the_account_page(
    world, as_, effects, who
):
    """Nothing is sent by looking; the confirm page, then the sole owner's
    email with the statement PDF for the year; recorded with its period."""
    year = timezone.localdate().year
    lot = world["sole_owner"].lot
    url = reverse("lot_statement_send", args=[lot.pk])
    assert 'data-testid="period-statement-send"' in page(
        as_(who), reverse("lot_ledger", args=[lot.pk])
    )
    confirm = page(as_(who), url, {"period": f"y{year}", "channel": "email"})
    assert 'data-testid="statement-send-confirm"' in confirm
    assert _statement_sends() == [] and not effects.emails
    assert as_(who).post(url, {"channel": "email", "period": f"y{year}"}).status_code == 302
    (msg,) = effects.emailed("sole_owner")
    _name, data, mimetype = msg.attachments[0]
    assert mimetype == "application/pdf" and "Summary for the period" in " ".join(pdf_pages(data))
    for key in ("tenant", "two_lots", "joint_a"):
        assert not effects.emailed(key), key
    (row,) = _statement_sends()
    assert row.period == f"y{year}" and row.account.lot_id == lot.pk


@pytest.mark.scenario("paper.statement_period")
@pytest.mark.parametrize("who", ("sole_owner", "tenant", "auditor", "two_lots", "sysadmin"))
def test_owners_contacts_and_read_only_staff_cannot_send_a_homes_statement(
    world, as_, effects, who
):
    """The home's own owner may not send it (403), nor the auditor; the
    home's tenant, another home's owner and the sysadmin cannot open the
    home's account at all (404)."""
    year = str(timezone.localdate().year)
    url = reverse("lot_statement_send", args=[world["sole_owner"].lot.pk])
    expected = 404 if who in ("tenant", "two_lots", "sysadmin") else 403
    assert as_(who).post(url, {"channel": "email", "period": f"y{year}"}).status_code == expected
    assert _statement_sends() == [] and not effects.emails


@pytest.mark.scenario("paper.statement_period", persona="anonymous")
def test_nobody_signed_in_is_sent_to_sign_in_from_the_statement_send(world, as_):
    url = reverse("lot_statement_send", args=[world["sole_owner"].lot.pk])
    assert to_sign_in(as_("anonymous").post(url, {"channel": "email"}))
    assert _statement_sends() == []


# --- transfer.former_owner_account (a dormant account still owing) -------------------------------


@pytest.fixture
def dormant(world):
    """Set-up: an unpaid charge on the former owner's closed account (the
    sold home), as a charge posted before the sale would leave it."""
    from community.models import Account
    from core.policy import SYSTEM
    from ledger import services as ledger
    from ledger.models import EntryKind

    lot = world.lots["sold"]
    with _sys():
        closed = Account.objects.get(lot=lot, closed_on__isnull=False)
    ledger.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=20_000,
        description="Unpaid charge before the sale (persona)",
        posted_on=timezone.localdate() - datetime.timedelta(days=60),
        account_id=closed.pk,
        actor=SYSTEM,
    )
    return closed


@pytest.mark.scenario("transfer.former_owner_account", persona="former_owner")
def test_the_former_owner_on_email_gets_the_monthly_statement_once_the_buyer_nothing(
    world, effects, dormant
):
    """The monthly statements run (the worker's task; no page): one email to
    the former owner with what is still due and the PDF; never the buyer."""
    from ledger import former_owners, statement_email

    assert dormant in former_owners.due_accounts()
    today = timezone.localdate()
    effects.mark()
    statement_email.send_monthly_statements(year=today.year, month=today.month)
    (msg,) = [
        m for m in effects.emailed("former_owner") if "Statement of your account for" in m.subject
    ]
    assert msg.to == [world["former_owner"].email]
    assert "still due" in msg.body and msg.attachments[0][2] == "application/pdf"
    assert not [
        m
        for m in effects.emailed("buyer")
        if "Statement of your account for" in m.subject and dormant.number in m.body
    ]
    (event,) = effects.audit("ledger.former_owner_statement_emailed")
    assert event.metadata == {
        "account_id": dormant.pk,
        "period": today.strftime("%Y-%m"),
        "recipients": 1,
    }
    effects.mark()
    statement_email.send_monthly_statements(year=today.year, month=today.month)
    assert not [
        m for m in effects.emailed("former_owner") if "Statement of your account" in m.subject
    ]
    assert not effects.audit("ledger.former_owner_statement_emailed")  # once a month


@pytest.mark.scenario("transfer.former_owner_account")
@pytest.mark.parametrize("who", ("president", "manager"))
def test_board_and_manager_post_the_paper_statement_to_the_former_owners_kept_address(
    world, as_, effects, dormant, who
):
    """Without notice consent: one click on Collections sends the paper
    statement to the address kept for them, never the sold home."""
    from community.models import ContactProfile

    with _sys():
        ContactProfile.objects.update_or_create(
            person=world["former_owner"].person,
            defaults={
                "electronic_notice_consent": False,
                "consent_changed_at": timezone.now(),
                "mail_to_home": False,
                "mail_street": "5 New Place",
                "mail_city": "Exampletown",
                "mail_state": "PA",
                "mail_zip": "19001",
            },
        )
    response = as_(who).post(reverse("former_owner_step", args=[dormant.pk]), {"step": "statement"})
    assert response.status_code == 302
    (mailing,) = effects.letters_for("former_owner")
    from comms import papermail

    (letter,) = papermail.letters(mailing)
    assert (
        "5 New Place" in letter["address"] and street(world.lots["sold"]) not in letter["address"]
    )
    assert not effects.letters_for("buyer")


@pytest.mark.scenario("transfer.former_owner_account")
@pytest.mark.parametrize("who", ("former_owner", "buyer", "sole_owner", "auditor"))
def test_owners_and_the_auditor_cannot_take_a_former_owners_collection_step(
    world, as_, effects, dormant, who
):
    response = as_(who).post(reverse("former_owner_step", args=[dormant.pk]), {"step": "statement"})
    assert response.status_code == 403
    assert not effects.mailings and not effects.emails


# --- Settings variants (owner 2026-12-08: "checks on/off ... covered in the persona tests") ------


@pytest.mark.scenario("inbox.access", persona="president")
@variants.cases("inbox.access")
def test_the_president_has_the_inbox_only_while_the_feature_is_on(world, as_, effects, variant):
    """D179: the one Inbox is also the owner questions list, so the board
    keeps it with the feature off; the email folders come only with it on."""
    on = variant.on("feature:inbox")
    response = as_("president").get(reverse("inbox"))
    assert response.status_code == 200
    assert ('data-testid="inbox-more"' in response.content.decode()) is on  # D200: More
    assert f'href="{reverse("inbox")}"' in page(as_("president"), reverse("home"))
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("inbox.board_voice", persona="sole_owner")
@variants.cases("inbox.board_voice")
def test_the_board_reply_email_carries_the_owners_reply_address_only_with_the_inbox_on(
    world, as_, effects, settings, variant
):
    from core import credentials

    settings.INBOX_REPLY_ADDRESS = REPLY  # the server is set up either way
    credentials.forget()
    req = request_for(world, "sole_owner")
    effects.mark()
    as_("treasurer").post(reverse("thread_post", args=["request", req.pk]), {"body": "On it."})
    (msg,) = effects.emailed("sole_owner")
    assert f"has replied to your request #{req.pk}" in msg.subject
    if variant.on("feature:inbox"):
        assert msg.reply_to == [reply_address(world, "sole_owner", req)]
    else:
        assert msg.reply_to == []


@pytest.mark.scenario("paper.service_send", persona="president")
@variants.cases("paper.service_send")
def test_send_through_the_service_exists_only_while_the_service_is_on(
    world, as_, effects, settings, monkeypatch, variant
):
    """Off, the mailing is printed and mailed by hand: no Send button, a
    Send is refused and nothing goes to PostGrid; on, it queues."""
    ready = _service_ready(world, settings, monkeypatch, feature=False)
    mailing = _letter_to_paper_homes(world)
    on = variant.on("feature:print_mail_service")
    html = page(as_("president"), reverse("paper_mail_detail", args=[mailing.pk]))
    assert ("Send through PostGrid" in html) is on
    assert reverse("paper_mail_letters", args=[mailing.pk]) in html  # print it yourself, always
    effects.mark()
    _press(as_("president"), mailing, ready)
    if on:
        (send,) = _sends(mailing)
        assert send.letters_total == mailing.letters_count and effects.audit(
            "mailing.service_queued"
        )
    else:
        assert _sends(mailing) == [] and ready["fake"].letters() == []
        assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("paper.prefer_email", persona="paper_owner")
@variants.cases("paper.prefer_email")
def test_the_paper_owners_own_choice_decides_whether_a_letter_with_the_box_goes(
    world, as_, variant
):
    """Email: no letter for their home in the paper mailing (an email instead,
    walked under notices); paper: a letter whose first page has the box."""
    from core import pdf

    mailing = _letter_to_paper_homes(world)
    on_paper = world["paper_owner"].person.pk in _paper_people(mailing)
    assert on_paper is (variant["delivery"] == "paper")
    first_line = street(world["paper_owner"].lot).splitlines()[0]
    pages = pdf_pages(
        as_("secretary").get(reverse("paper_mail_letters", args=[mailing.pk])).content
    )
    mine = [p for p in pages if first_line in p and "Dear" in p]
    assert len(mine) == (1 if on_paper else 0)
    if on_paper:
        assert pdf.PE_TITLE in mine[0]


@pytest.mark.scenario("mail.hold_area", persona="sole_owner")
@variants.cases("mail.hold_area")
def test_the_boards_reply_email_reaches_the_owner_unless_the_production_hold_is_on(
    world, as_, effects, variant
):
    from comms.models import HeldMessage

    req = request_for(world, "sole_owner")
    effects.mark()
    before = HeldMessage.objects.count()
    as_("treasurer").post(reverse("thread_post", args=["request", req.pk]), {"body": "On it."})
    held = variant["mail_hold"] == "held"
    assert bool([m for m in effects.emailed("sole_owner") if "has replied" in m.subject]) is (
        not held
    )
    assert HeldMessage.objects.count() == before + (1 if held else 0)
    assert len(messages_on(req)) == 1  # the reply is on the thread either way


@pytest.mark.scenario("mail.one_owner_area", persona="sole_no_login")
@variants.cases("mail.one_owner_area")
def test_the_co_owners_paper_statement_follows_the_one_owner_rule(world, variant):
    """The home the director (email) shares with the owner recorded as sole
    (paper): with the rule off the co-owner gets a paper statement, on it is
    left out and listed as covered."""
    _statement_rules(world, one_owner=None)
    lots, covered = _statement_lots()
    home = world.lots["demo_join"].pk
    if variant["rule:notices.one_owner_by_email_is_enough"] == "true":
        assert home not in lots
        assert (home, [world["sole_no_login"].person.pk]) in [(lot, list(p)) for lot, p in covered]
    else:
        assert home in lots and covered == []
    assert world["paper_no_login"].lot.pk in lots  # no owner of that home gets email
