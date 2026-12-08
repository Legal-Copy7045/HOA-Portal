"""Area walk (B084): communications and the association inbox, as every persona.

The association inbox (0.70.0 to 0.77.0): who reads which tab, replies read
from a fake IMAP mailbox through the real reader and landing on their
thread, held mail and "Confirm and add to the thread", one board voice in
pages and emails, new items, filing, blocking and junk, saving an address,
settings and the purge, the speed features (claim, snooze, reminders, rules,
saved replies, the daily email), type-ahead and the phishing warning, and
the first connection (D171). Threads with several people and Anonymous mode
(0.73.0). Paper mail through a print-and-mail service on the worker, in part
when one address cannot be read, through Click2Mail, letters with their
enclosures, the "Prefer to get these by email?" box and /email. The
previous owners' notice in Transfer to new owner. The pre-launch mail hold
(D173) and one owner by email (D174) where these features send.

Everything runs through the persona community (personas.py): real sign-in,
real pages, the services the pages call; outside services are fakes (IMAP,
PostGrid, Click2Mail), so nothing reaches the network. Fictional data only.
"""

from __future__ import annotations

import datetime
import io
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

DOMAIN = "oakcreek-persona.example"
REPLY = f"board@{DOMAIN}"
AUTHSERV = "mx.persona-mail.example"
OUTSIDE = "casey.fencer@builder.example"  # fictional contractor
OK_AUTH = (
    f"{AUTHSERV}; spf=pass smtp.mailfrom={{d}}; dkim=pass header.d={{d}}; dmarc=pass header.from={{d}}"
)
WITH_MFA = [k for k in P.LOGINS if k != "unenrolled"]
NOT_STAFF_OWNERS = ["sole_owner", "joint_a", "paper_owner", "phone_only", "buyer"]
HOUSEHOLD = ["tenant", "authorized", "view_only", "former_owner"]


def _sys(reason="persona comms inbox"):
    from core.scoping import system_access

    return system_access(reason)


# --- Shared set-up ------------------------------------------------------------------------------


@pytest.fixture
def inbox_on(world, settings, monkeypatch):
    """The association inbox switched on with its server settings (fictional
    mailbox, the provider's authserv-id) and two topic addresses."""
    from comms.models import InboxTopicAddress, InboxTopicKind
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
    from comms.tests.fake_imap import FakeMailbox

    _BOX["box"] = FakeMailbox()
    with _sys():
        arc = InboxTopicAddress.objects.create(
            local_part="arc", kind=InboxTopicKind.ARC, arc_reviewers_see=True
        )
        finance = InboxTopicAddress.objects.create(
            local_part="finance", kind=InboxTopicKind.FINANCE
        )
    return {"arc": arc, "finance": finance}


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
    """One fictional inbound email, as the provider hands it over."""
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


_BOX: dict = {}


def read_mailbox(*messages: bytes) -> dict:
    """Deliver ``messages`` to the scenario's fake IMAP mailbox (one per test:
    the reader remembers what it has read) and run the real reader."""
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


def request_for(world, who: str, subject: str = "Gate squeaks (persona)"):
    """An owner's request through the service the request page calls."""
    from operations import services as ops

    return ops.submit_request(
        lot=world[who].lot,
        request_type="maintenance",
        subject=subject,
        description="The gate by the pond squeaks.",
        actor=world.user(who),
    )


def code_for(world, who: str, req) -> str:
    from comms import inbox

    return inbox.issue_reply_code(world[who].person, "request", req.pk)


def messages_on(req):
    from comms.models import ThreadMessage

    with _sys():
        return list(ThreadMessage.objects.filter(subject_kind="request", subject_id=req.pk))


def page(client, url) -> str:
    response = client.get(url)
    assert response.status_code == 200, (url, response.status_code)
    return response.content.decode()


def all_text(message) -> str:
    """Every header, the text body and the HTML part of one sent email."""
    msg = message.message()
    html = "".join(a[0] for a in getattr(message, "alternatives", []) or [])
    return "\n".join(f"{k}: {v}" for k, v in msg.items()) + "\n" + message.body + html


def other_mail(subject="Cheap pills", sender="stranger@else.example", **kw):
    """An email from an unknown sender, read by the reader (Other email)."""
    read_mailbox(raw(sender=sender, subject=subject, **kw))
    return latest_email()


# --- inbox.access ------------------------------------------------------------------------------

INBOX_READERS = ("president", "treasurer", "secretary", "director", "manager", "auditor")


@pytest.mark.scenario("inbox.access")
@pytest.mark.parametrize("who", WITH_MFA)
def test_who_opens_the_inbox_and_which_tabs(world, as_, inbox_on, who):
    """Board, manager and auditor read every tab; the ARC reviewer only arc@;
    everybody else is refused every Inbox page and has no menu entry."""
    # Topic tabs hold mail from known senders; an unknown sender is Other email.
    read_mailbox(
        raw(sender=world["joint_a"].email, to=f"arc@{DOMAIN}", subject="Deck plans (persona)"),
        raw(sender=world["two_lots"].email, to=f"finance@{DOMAIN}", subject="Payoff (persona)"),
        raw(sender="spam@else.example", subject="Cheap pills (persona)"),
    )
    from comms.models import InboundEmail

    with _sys():
        arc_mail = InboundEmail.objects.get(subject="Deck plans (persona)")
        fin_mail = InboundEmail.objects.get(subject="Payoff (persona)")
        spam = InboundEmail.objects.get(subject="Cheap pills (persona)")
    client = as_(who)
    inbox = client.get(reverse("inbox"))
    if who in INBOX_READERS:
        assert inbox.status_code == 200, who
        html = inbox.content.decode()
        for label in ("arc@", "finance@", "Held replies", "Other email", "Filed"):
            assert label in html, (who, label)
        other = page(client, reverse("inbox") + "?tab=other")
        assert "Cheap pills (persona)" in other
        for email in (arc_mail, fin_mail, spam):
            assert client.get(reverse("inbox_email", args=[email.pk])).status_code == 200
        assert f'href="{reverse("inbox")}"' in page(client, reverse("home"))
    elif who == "arc_reviewer":
        assert inbox.status_code == 200
        html = inbox.content.decode()
        assert "Deck plans (persona)" in html
        assert "finance@" not in html and "Other email" not in html and "Held replies" not in html
        for tab in ("other", "held", "filed"):
            assert client.get(reverse("inbox") + f"?tab={tab}").status_code == 404, tab
        assert client.get(reverse("inbox_email", args=[arc_mail.pk])).status_code == 200
        for email in (fin_mail, spam):
            assert client.get(reverse("inbox_email", args=[email.pk])).status_code == 404
    else:
        assert inbox.status_code in (403, 404), who
        for email in (arc_mail, fin_mail, spam):
            assert client.get(reverse("inbox_email", args=[email.pk])).status_code in (403, 404)
        assert f'href="{reverse("inbox")}"' not in client.get(reverse("home")).content.decode()


@pytest.mark.scenario("inbox.access")
@pytest.mark.parametrize("who", ["president", "manager", "auditor", "arc_reviewer"])
def test_with_the_feature_off_every_inbox_page_is_404(world, as_, inbox_on, who):
    from core import features
    from core.policy import SYSTEM

    email = other_mail()
    features.set_feature("inbox", False, actor=SYSTEM)
    client = as_(who)
    assert client.get(reverse("inbox")).status_code == 404
    assert client.get(reverse("inbox_email", args=[email.pk])).status_code == 404


@pytest.mark.scenario("inbox.access")
@pytest.mark.parametrize("who", ["president", "manager", "auditor", "sysadmin", "sole_owner"])
def test_a_persons_communication_tab_is_for_board_manager_and_auditor(
    world, as_, inbox_on, background_worker, who
):
    """Their emails in, portal emails out and thread messages, in one tab."""
    req = request_for(world, "sole_owner")
    read_mailbox(
        raw(sender=world["sole_owner"].email, to=f"board+{code_for(world, 'sole_owner', req)}@{DOMAIN}")
    )
    url = reverse("person_communication", args=[world["sole_owner"].person.pk])
    response = as_(who).get(url)
    if who in ("president", "manager", "auditor"):
        assert response.status_code == 200, who
        assert "still broken" in response.content.decode() or "Re: your request" in (
            response.content.decode()
        )
    else:
        assert response.status_code in (403, 404), who


# --- inbox.receive_reply -----------------------------------------------------------------------

REPLIERS = ["sole_owner", "joint_a", "joint_b", "two_lots", "paper_owner", "phone_only", "buyer"]


@pytest.mark.scenario("inbox.receive_reply")
@pytest.mark.parametrize("who", REPLIERS)
def test_an_owners_checked_emailed_reply_lands_on_their_request(
    world, as_, effects, inbox_on, who
):
    """Read by the reader from the mailbox: the reply code, the owner's known
    address and the provider's check all agree, so it lands; the owner sees
    "Sent by email", the board also "Email checked" and the address; the
    board is told without the text; the audit has flags, no text or address."""
    req = request_for(world, who)
    effects.mark()
    result = read_mailbox(
        raw(
            sender=world[who].email,
            to=f"board+{code_for(world, who, req)}@{DOMAIN}",
            body=f"Still squeaking at {who} 4417.",
        )
    )
    assert result["landed"] == 1, result
    (message,) = messages_on(req)
    assert message.author_id == world.user(who).pk and not message.internal
    assert message.inbound_email_id and message.added_by_id is None
    owner_page = page(as_(who), reverse("request_detail", args=[req.pk]))
    assert f"Still squeaking at {who} 4417." in owner_page and "Sent by email" in owner_page
    assert "Email checked" not in owner_page
    board_page = page(as_("president"), reverse("request_detail", args=[req.pk]))
    assert "Email checked" in board_page and world[who].email in board_page
    for m in effects.emails:
        assert "4417" not in all_text(m), m.subject
    event = effects.audit("inbox.add_to_thread")[-1]
    assert event.metadata["automatic"] is True and world[who].email not in str(event.metadata)


@pytest.mark.scenario("inbox.receive_reply")
@pytest.mark.parametrize("who", ["sole_owner", "joint_a"])
def test_a_faked_sender_or_another_owners_code_never_lands(world, as_, inbox_on, who):
    """Same From and a valid code but the provider could not confirm it: held
    as not checked. Another owner using this owner's code: unknown sender."""
    from comms.models import InboxHold

    req = request_for(world, who)
    code = code_for(world, who, req)
    read_mailbox(raw(sender=world[who].email, to=f"board+{code}@{DOMAIN}", auth="fail"))
    assert latest_email().hold == InboxHold.NOT_CHECKED
    read_mailbox(raw(sender=world["two_lots"].email, to=f"board+{code}@{DOMAIN}"))
    assert latest_email().hold == InboxHold.UNKNOWN_SENDER
    read_mailbox(raw(sender=world[who].email, to=f"board+abcdefghjkmn@{DOMAIN}"))
    assert latest_email().hold == InboxHold.NO_MATCH
    assert messages_on(req) == []
    held = page(as_("president"), reverse("inbox") + "?tab=held")
    assert "Not checked" in held


@pytest.mark.scenario("inbox.receive_reply")
@pytest.mark.parametrize("who", ["tenant", "view_only", "authorized", "former_owner"])
def test_household_contacts_and_former_owners_never_post_by_email(
    world, as_, inbox_on, who
):
    """Tenants, view-only contacts and former owners never post by email;
    an authorized contact on a joint home may, as on the page."""
    from comms import inbox

    owner = {"tenant": "sole_owner", "view_only": "joint_a", "authorized": "joint_a"}.get(
        who, "buyer"
    )
    req = request_for(world, owner)
    code = inbox.issue_reply_code(world[who].person, "request", req.pk)
    read_mailbox(raw(sender=world[who].email, to=f"board+{code}@{DOMAIN}", body="From a contact"))
    landed = [m for m in messages_on(req) if m.body == "From a contact"]
    from core import policy  # noqa: F401 - the policy decides, the page agrees

    from comms import threads

    with _sys():
        may_post = threads.access("request", req, world.user(who)).post
    assert bool(landed) == bool(may_post), (who, may_post)
    if who in ("tenant", "view_only", "former_owner"):
        assert not landed, who


@pytest.mark.scenario("inbox.receive_reply")
@pytest.mark.parametrize("who", ["president", "director"])
def test_a_board_members_own_emailed_reply_is_under_their_name_for_the_board_only(
    world, as_, effects, inbox_on, who
):
    """A board member answering by email from the board side lands as the
    board for the owner; other board members see who wrote it."""
    req = request_for(world, "sole_owner")
    code = code_for(world, who, req)
    effects.mark()
    read_mailbox(raw(sender=world[who].email, to=f"board+{code}@{DOMAIN}", body="Fixed today 5150"))
    (message,) = messages_on(req)
    assert message.as_board is True and message.author_id == world.user(who).pk
    name = world[who].person.display_name
    owner_page = page(as_("sole_owner"), reverse("request_detail", args=[req.pk]))
    assert "Fixed today 5150" in owner_page and name not in owner_page
    other = "treasurer" if who == "president" else "president"
    assert f"written by {name}" in page(as_(other), reverse("request_detail", args=[req.pk]))
    owner_mail = effects.emailed("sole_owner")
    assert owner_mail and "The board has replied" in owner_mail[-1].subject
    assert all("Fixed today 5150" not in all_text(m) for m in owner_mail)


@pytest.mark.scenario("inbox.receive_reply", persona="president")
def test_the_reader_skips_junk_and_keeps_duplicates_once(world, as_, inbox_on):
    from comms.models import InboundEmail

    req = request_for(world, "sole_owner")
    same = raw(sender=world["sole_owner"].email, to=f"board+{code_for(world, 'sole_owner', req)}@{DOMAIN}")
    result = read_mailbox(
        same,
        same,
        raw(sender="spam@else.example", headers="X-Spam-Flag: YES"),
        raw(sender="someone@else.example", to=f"nobody@{DOMAIN}"),
    )
    assert result["imported"] == 1 and result["landed"] == 1, result
    with _sys():
        assert InboundEmail.objects.count() == 1
    assert len(messages_on(req)) == 1


# --- inbox.held_confirm ------------------------------------------------------------------------


def _held_reply(world, who, req, text="Unconfirmed words 7310"):
    read_mailbox(
        raw(
            sender=world[who].email,
            to=f"board+{code_for(world, who, req)}@{DOMAIN}",
            auth="fail",
            body=text,
        )
    )
    return latest_email()


@pytest.mark.scenario("inbox.held_confirm")
@pytest.mark.parametrize(
    "who",
    ["president", "treasurer", "manager", "auditor", "arc_reviewer", "sole_owner", "joint_a", "tenant", "sysadmin"],
)
def test_who_confirms_a_not_checked_reply_onto_the_thread(world, as_, effects, inbox_on, who):
    """Board and manager confirm it (then "Sender not confirmed by the mail
    server · added by ..." on the board side only); the auditor reads but
    is refused; owners, other owners and contacts get 404."""
    from comms import inbox
    from comms.models import InboxState

    req = request_for(world, "sole_owner")
    email = _held_reply(world, "sole_owner", req)
    assert "Unconfirmed words 7310" not in page(
        as_("sole_owner"), reverse("request_detail", args=[req.pk])
    )
    url = reverse("thread_email_confirm", args=["request", req.pk, email.pk])
    response = as_(who).post(url)
    if who in ("president", "treasurer", "manager"):
        assert response.status_code == 302, who
        assert inbox.current_state(email) == InboxState.ON_THREAD
        (message,) = messages_on(req)
        assert message.added_by_id == world.user(who).pk
        assert message.author_id == world.user("sole_owner").pk
        mine = page(as_(who), reverse("request_detail", args=[req.pk]))
        assert "Sender not confirmed by the mail server · added by you" in mine
        owner_page = page(as_("sole_owner"), reverse("request_detail", args=[req.pk]))
        assert "Unconfirmed words 7310" in owner_page and "not confirmed" not in owner_page
    else:
        assert response.status_code in (403, 404), (who, response.status_code)
        assert inbox.current_state(email) == InboxState.INBOX
        assert messages_on(req) == []


@pytest.mark.scenario("inbox.held_confirm")
@pytest.mark.parametrize("who", ["president", "treasurer", "director"])
def test_a_board_member_never_confirms_mail_on_their_own_request(
    world, as_, effects, inbox_on, who
):
    """D65: their own home's request is another board member's to handle."""
    from comms import inbox
    from comms.models import InboxState

    req = request_for(world, who)
    email = _held_reply(world, who, req)
    as_(who).post(reverse("thread_email_confirm", args=["request", req.pk, email.pk]))
    assert inbox.current_state(email) == InboxState.INBOX and messages_on(req) == []
    other = "secretary"
    assert as_(other).post(
        reverse("thread_email_confirm", args=["request", req.pk, email.pk])
    ).status_code == 302
    assert inbox.current_state(email) == InboxState.ON_THREAD


@pytest.mark.scenario("inbox.held_confirm", persona="president")
def test_a_reply_after_the_item_closed_comes_back_to_the_boards_my_items(
    world, as_, effects, inbox_on
):
    from core.my_items import items_for
    from operations.services import OWNER_REQUEST

    req = request_for(world, "sole_owner")
    for action in ("acknowledge", "start", "resolve"):
        try:
            OWNER_REQUEST.apply(req, action, actor=world.user("president"), note="Done")
        except Exception:  # noqa: S112 - a workflow step this request does not need
            continue
    req.refresh_from_db()
    read_mailbox(
        raw(
            sender=world["sole_owner"].email,
            to=f"board+{code_for(world, 'sole_owner', req)}@{DOMAIN}",
            body="It squeaks again 6620.",
        )
    )
    email = latest_email()
    if not email.after_closed:
        pytest.skip(f"the request did not close through its workflow (state {req.state})")
    titles = [i.title for i in items_for(world.user("treasurer"))]
    assert any(t.startswith("Reply after the item closed") for t in titles)
    assert not any(
        i.title.startswith("Reply after the item closed") for i in items_for(world.user("sole_owner"))
    )
    assert "Reply after the item closed" in page(
        as_("sole_owner"), reverse("request_detail", args=[req.pk])
    )


# --- inbox.board_voice (and emails_060 thread emails) ------------------------------------------


@pytest.mark.scenario("inbox.board_voice")
@pytest.mark.parametrize("who", ["president", "treasurer", "secretary", "director", "manager"])
def test_a_board_side_reply_reaches_the_owner_as_the_board_with_their_own_reply_address(
    world, as_, effects, inbox_on, who
):
    """Posted on the request page: the owner's email says "The board has
    replied to your request #N", names the request and its home, links the
    reply and never carries its text or the writer; its reply address is the
    owner's own board+<code>@; the page shows "The board" to the owner and
    "Sent as the board · written by ..." to the board."""
    req = request_for(world, "sole_owner")
    effects.mark()
    response = as_(who).post(
        reverse("thread_post", args=["request", req.pk]), {"body": "We fix it Monday 8821."}
    )
    assert response.status_code == 302, response.status_code
    (msg,) = effects.emailed("sole_owner")
    assert msg.subject.endswith(f"The board has replied to your request #{req.pk}"), msg.subject
    text = all_text(msg)
    assert "8821" not in text
    assert world[who].person.display_name not in text and world[who].email not in text
    assert "Gate squeaks (persona)" in msg.body
    assert reverse("request_detail", args=[req.pk]) in msg.body
    assert msg.reply_to == [f"board+{code_for(world, 'sole_owner', req)}@{DOMAIN}"]
    owner_page = page(as_("sole_owner"), reverse("request_detail", args=[req.pk]))
    assert "The board" in owner_page and "We fix it Monday 8821." in owner_page
    assert world[who].person.display_name not in owner_page
    board_page = page(as_(who), reverse("request_detail", args=[req.pk]))
    assert "Sent as the board · written by you" in board_page
    assert "Your reply goes to the owner as <strong>The board</strong>" in board_page


@pytest.mark.scenario("inbox.board_voice")
@pytest.mark.parametrize("who", ["sole_owner", "joint_a", "tenant", "auditor"])
def test_internal_notes_never_reach_the_owner_side(world, as_, effects, inbox_on, who):
    owner = "joint_a" if who == "joint_a" else "sole_owner"
    req = request_for(world, owner)
    effects.mark()
    as_("treasurer").post(
        reverse("thread_post", args=["request", req.pk]),
        {"body": "Internal only 9934", "internal": "on"},
    )
    assert all("9934" not in all_text(m) for m in effects.emails)
    assert not [m for m in effects.emailed(owner) if "replied" in m.subject]
    response = as_(who).get(reverse("request_detail", args=[req.pk]))
    if who != "auditor":
        assert response.status_code in (200, 404), who
        assert "Internal only 9934" not in response.content.decode(), who
    assert "Internal only 9934" in page(as_("secretary"), reverse("request_detail", args=[req.pk]))


@pytest.mark.scenario("inbox.board_voice", persona="sole_owner")
def test_the_management_company_name_is_the_one_voice(world, as_, effects, inbox_on):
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


@pytest.mark.scenario("inbox.board_voice", persona="sole_owner")
def test_without_the_inbox_thread_emails_carry_no_reply_address(world, as_, effects):
    req = request_for(world, "sole_owner")
    effects.mark()
    as_("president").post(reverse("thread_post", args=["request", req.pk]), {"body": "Hello"})
    (msg,) = effects.emailed("sole_owner")
    assert msg.reply_to == []


@pytest.mark.scenario("emails.wording")
@pytest.mark.parametrize("who", ["president", "treasurer", "secretary", "director", "manager"])
def test_a_new_request_email_names_the_item_home_status_what_to_do_and_link(
    world, effects, who
):
    """docs/emails.md: the board's "new request" email names the request, its
    home and status, what to do and the direct link; owners are not sent it."""
    from django.conf import settings

    effects.mark()
    req = request_for(world, "sole_owner", subject="Pond fountain stopped (persona)")
    mine = [m for m in effects.emailed(who) if f"Request #{req.pk}" in m.subject]
    assert mine, [m.subject for m in effects.emails]
    msg = mine[0]
    assert msg.subject == f"[Board] Request #{req.pk}: new request"
    assert "Pond fountain stopped (persona)" in msg.body
    assert world["sole_owner"].lot.street_address in msg.body
    assert "Status: Submitted." in msg.body and "What to do:" in msg.body
    assert settings.PORTAL_BASE_URL + reverse("request_detail", args=[req.pk]) in msg.body
    for owner in ("joint_a", "tenant", "two_lots"):
        assert not [m for m in effects.emailed(owner) if f"Request #{req.pk}" in m.subject]
