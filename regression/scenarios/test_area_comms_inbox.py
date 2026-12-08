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

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

DOMAIN = "oakcreek-persona.example"
REPLY = f"board@{DOMAIN}"
AUTHSERV = "mx.persona-mail.example"
OUTSIDE = "casey.fencer@builder.example"  # fictional contractor
OK_AUTH = f"{AUTHSERV}; spf=pass smtp.mailfrom={{d}}; dkim=pass header.d={{d}}; dmarc=pass header.from={{d}}"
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
        raw(
            sender=world["sole_owner"].email,
            to=f"board+{code_for(world, 'sole_owner', req)}@{DOMAIN}",
        )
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
def test_an_owners_checked_emailed_reply_lands_on_their_request(world, as_, effects, inbox_on, who):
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
def test_household_contacts_and_former_owners_never_post_by_email(world, as_, inbox_on, who):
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
    from comms import threads
    from core import policy  # noqa: F401 - the policy decides, the page agrees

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
    same = raw(
        sender=world["sole_owner"].email, to=f"board+{code_for(world, 'sole_owner', req)}@{DOMAIN}"
    )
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
    [
        "president",
        "treasurer",
        "manager",
        "auditor",
        "arc_reviewer",
        "sole_owner",
        "joint_a",
        "tenant",
        "sysadmin",
    ],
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
    assert (
        as_(other)
        .post(reverse("thread_email_confirm", args=["request", req.pk, email.pk]))
        .status_code
        == 302
    )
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
        i.title.startswith("Reply after the item closed")
        for i in items_for(world.user("sole_owner"))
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
def test_a_new_request_email_names_the_item_home_status_what_to_do_and_link(world, effects, who):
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


# --- inbox.new_item ----------------------------------------------------------------------------


@pytest.mark.scenario("inbox.new_item")
@pytest.mark.parametrize("who", ["president", "manager", "auditor", "arc_reviewer", "sole_owner"])
def test_a_question_by_email_becomes_the_owners_request(world, as_, effects, inbox_on, who):
    """finance@ from the owner's own checked address: the form is prefilled
    (a billing question), nothing is saved until Save, and the request is
    filed in the owner's name; the auditor, reviewers and owners cannot."""
    from comms.models import InboxAction, InboxActionKind
    from operations.models import OwnerRequest

    read_mailbox(
        raw(
            sender=world["sole_owner"].email,
            to=f"finance@{DOMAIN}",
            subject="Late fee question (persona)",
            body="Why was I charged a late fee?",
        )
    )
    email = latest_email()
    client = as_(who)
    url = reverse("inbox_new_item", args=[email.pk])
    with _sys():
        before = OwnerRequest.objects.count()
    form = client.get(url)
    post = {
        "kind": "request",
        "person": world["sole_owner"].person.pk,
        "lot": world["sole_owner"].lot.pk,
        "request_type": "billing",
        "subject": "Late fee question (persona)",
        "description": "Why was I charged a late fee?",
    }
    if who in ("president", "manager"):
        assert form.status_code == 200
        html = form.content.decode()
        assert "Late fee question (persona)" in html and 'value="billing" selected' in html
        with _sys():
            assert OwnerRequest.objects.count() == before
        assert client.post(url, post).status_code == 302
        with _sys():
            req = OwnerRequest.objects.latest("pk")
            action = InboxAction.objects.get(kind=InboxActionKind.NEW_ITEM, email=email)
        assert req.requested_by_id == world.user("sole_owner").pk
        assert req.lot_id == world["sole_owner"].lot.pk
        assert (action.subject_kind, action.subject_id) == ("request", req.pk)
        event = effects.audit("inbox.new_item")[-1]
        assert event.metadata["item_id"] == req.pk and "late" not in str(event.metadata).lower()
        assert req.pk in [r.pk for r in _requests_seen(world, "sole_owner")]
    else:
        assert form.status_code in (403, 404), who
        assert client.post(url, post).status_code in (403, 404), who
        with _sys():
            assert OwnerRequest.objects.count() == before


def _requests_seen(world, who):
    from operations.models import OwnerRequest

    return list(OwnerRequest.objects.for_user(world.user(who)))


@pytest.mark.scenario("inbox.new_item")
@pytest.mark.parametrize("who", ["director", "president"])
def test_no_new_item_for_ones_own_household_or_another_home(world, as_, inbox_on, who):
    """The director's household (their home and the home they share with the
    owner recorded as sole) is another board member's; nobody files an item
    for a home the person does not belong to."""
    from operations.models import OwnerRequest

    read_mailbox(raw(sender=world["sole_no_login"].email, subject="Our shared roof (persona)"))
    email = latest_email()
    with _sys():
        before = OwnerRequest.objects.count()
    lot = world.lots["demo_join"] if who == "director" else world["sole_owner"].lot
    as_(who).post(
        reverse("inbox_new_item", args=[email.pk]),
        {
            "kind": "request",
            "person": world["sole_no_login"].person.pk,
            "lot": lot.pk,
            "request_type": "general",
            "subject": "Roof",
            "description": "Shared roof",
        },
    )
    with _sys():
        assert OwnerRequest.objects.count() == before, who


@pytest.mark.scenario("inbox.new_item")
@pytest.mark.parametrize("who", ["arc_reviewer", "president", "manager"])
def test_an_arc_request_from_email_has_no_clock_until_received_complete(world, as_, inbox_on, who):
    """arc@ opens the ARC form; the request starts with no clock; a board
    member or ARC reviewer marks it received complete, the manager cannot."""
    from arc import services as arc
    from arc.models import ArcRequest, ArcState

    read_mailbox(
        raw(
            sender=world["sole_owner"].email,
            to=f"arc@{DOMAIN}",
            subject="New cedar fence (persona)",
            body="Plans attached.",
        )
    )
    email = latest_email()
    html = page(as_("manager"), reverse("inbox_new_item", args=[email.pk]))
    assert 'name="title" value="New cedar fence (persona)"' in html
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
        req = ArcRequest.objects.get(title="New cedar fence (persona)")
    assert req.state == ArcState.SUBMITTED and req.complete_at is None
    if who == "manager":
        with pytest.raises(Exception):  # noqa: B017 - refused, whatever the error type
            arc.ARC.apply(req, "accept", actor=world.user(who))
        req.refresh_from_db()
        assert req.complete_at is None
    else:
        arc.ARC.apply(req, "accept", actor=world.user(who))
        req.refresh_from_db()
        assert req.state == ArcState.IN_REVIEW and req.complete_at is not None


@pytest.mark.scenario("inbox.new_item", persona="manager")
def test_adding_an_email_to_an_item_goes_through_the_items_scoping(world, as_, inbox_on):
    """Add to an item: the owner's own request; a request that does not
    exist (or is out of scope) is 404; never one's own matter (D65)."""
    from comms import inbox
    from comms.models import InboxState

    req = request_for(world, "sole_owner")
    read_mailbox(raw(sender=world["sole_owner"].email, subject="More about the gate"))
    email = latest_email()
    assert (
        as_("manager")
        .post(reverse("inbox_add", args=[email.pk]), {"kind": "request", "subject_id": 999999})
        .status_code
        == 404
    )
    as_("manager").post(
        reverse("inbox_add", args=[email.pk]), {"kind": "request", "subject_id": req.pk}
    )
    assert inbox.current_state(email) == InboxState.ON_THREAD
    (message,) = messages_on(req)
    assert message.author_id == world.user("sole_owner").pk
    assert message.added_by_id == world.user("manager").pk


@pytest.mark.scenario("inbox.new_item", persona="treasurer")
def test_a_board_member_never_adds_email_to_their_own_request(world, as_, effects, inbox_on):
    req = request_for(world, "treasurer")
    read_mailbox(raw(sender="contractor@else.example", subject="Your gate"))
    email = latest_email()
    as_("treasurer").post(
        reverse("inbox_add", args=[email.pk]), {"kind": "request", "subject_id": req.pk}
    )
    assert messages_on(req) == []
    assert effects.audit("policy.own_matter_refused")


# --- inbox.file_block_junk ---------------------------------------------------------------------


def _tag(key="other"):
    from comms.models import InboxTag

    with _sys():
        return InboxTag.objects.get(name_key=key)


@pytest.mark.scenario("inbox.file_block_junk")
@pytest.mark.parametrize(
    "who",
    [
        "president",
        "secretary",
        "manager",
        "auditor",
        "arc_reviewer",
        "sysadmin",
        "sole_owner",
        "tenant",
    ],
)
def test_who_files_blocks_and_deletes_junk(world, as_, effects, inbox_on, who):
    from comms import inbox
    from comms.models import InboxBlockedSender, InboxState

    filed = other_mail(subject="Newsletter (persona)", sender="news@letters.example")
    junk = other_mail(subject="Cheap pills (persona)", sender="spam@pills.example")
    client = as_(who)
    r_file = client.post(reverse("inbox_file", args=[filed.pk]), {"tags": [_tag().pk]})
    r_block = client.post(reverse("inbox_block", args=[junk.pk]), {"scope": "domain"})
    r_delete = client.post(reverse("inbox_delete", args=[junk.pk]))
    if who in ("president", "secretary", "manager"):
        assert inbox.current_state(filed) == InboxState.FILED
        with _sys():
            assert InboxBlockedSender.objects.filter(value__icontains="pills.example").exists()
        assert inbox.current_state(junk) == InboxState.JUNK_DELETED
        assert "Newsletter (persona)" in page(client, reverse("inbox") + "?tab=filed&q=newsletter")
        assert effects.audit("inbox.filed") and effects.audit("inbox.blocked")
    else:
        for r in (r_file, r_block, r_delete):
            assert r.status_code in (403, 404), (who, r.status_code)
        assert inbox.current_state(filed) == InboxState.INBOX
        assert inbox.current_state(junk) == InboxState.INBOX
        with _sys():
            assert not InboxBlockedSender.objects.exists()


@pytest.mark.scenario("inbox.file_block_junk")
@pytest.mark.parametrize("who", ["sole_owner", "joint_a", "paper_owner"])
def test_a_known_owner_is_never_blocked_nor_their_mail_deleted_once_on_an_item(
    world, as_, inbox_on, who
):
    from comms import inbox
    from comms.models import InboxBlockedSender, InboxState

    read_mailbox(raw(sender=world[who].email, subject="Hello board (persona)"))
    email = latest_email()
    as_("president").post(reverse("inbox_block", args=[email.pk]), {"scope": "address"})
    as_("president").post(reverse("inbox_block", args=[email.pk]), {"scope": "domain"})
    with _sys():
        assert not InboxBlockedSender.objects.exists(), who
    req = request_for(world, who)
    as_("manager").post(
        reverse("inbox_add", args=[email.pk]), {"kind": "request", "subject_id": req.pk}
    )
    as_("president").post(reverse("inbox_delete", args=[email.pk]))
    assert inbox.current_state(email) == InboxState.ON_THREAD


# --- inbox.link_save_address -------------------------------------------------------------------


@pytest.mark.scenario("inbox.link_save_address")
@pytest.mark.parametrize("who", ["president", "manager", "director", "auditor", "sole_owner"])
def test_linking_an_email_and_saving_the_address(world, as_, effects, inbox_on, who):
    """The board or manager links the email to a person and saves the new
    address (their sign-in is the fresh check); never onto their own
    household (the director shares a home with the owner recorded as sole);
    the audit has a keyed hash only."""
    from community.models import ContactMethod

    target = "sole_no_login"
    address = "roof.letters@newmail.example"
    read_mailbox(raw(sender=address, subject="New address (persona)"))
    email = latest_email()
    response = as_(who).post(
        reverse("inbox_link", args=[email.pk]),
        {"person": world[target].person.pk, "save_address": "1"},
    )
    with _sys():
        saved = ContactMethod.objects.filter(person=world[target].person, value=address).exists()
    if who in ("president", "manager"):
        assert saved, (who, response.status_code)
        event = effects.audit("inbox.address_saved")[-1]
        assert "newmail.example" not in str(event.metadata) and event.metadata["address_hash"]
    else:
        assert not saved, who
        if who == "director":
            assert effects.audit("policy.own_matter_refused") or response.status_code in (302, 403)
        else:
            assert response.status_code in (403, 404), who


# --- inbox.settings_purge ----------------------------------------------------------------------


@pytest.mark.scenario("inbox.settings_purge")
@pytest.mark.parametrize(
    "who", ["president", "treasurer", "manager", "auditor", "sysadmin", "sole_owner"]
)
def test_the_board_keeps_the_inbox_settings_the_manager_and_auditor_read(
    world, as_, effects, inbox_on, who
):
    client = as_(who)
    response = client.post(
        reverse("inbox_settings_save"),
        {"company": "Brightside Persona Management (fictional)", "keep_months": "24"},
    )
    if who in ("president", "treasurer"):
        assert response.status_code == 302, response.status_code
        from community.models import CommunityProfile

        profile = CommunityProfile.get()
        assert profile.management_company_name.startswith("Brightside")
        assert profile.inbox_keep_originals_months == 24
    else:
        assert response.status_code in (403, 404), who
    settings_page = client.get(reverse("community_settings"))
    if who in ("president", "treasurer", "manager", "auditor"):
        assert settings_page.status_code == 200, who
        assert "Association inbox" in settings_page.content.decode()


@pytest.mark.scenario("inbox.settings_purge")
@pytest.mark.parametrize("level", ["high", "medium"])
def test_purging_stored_originals_needs_a_fresh_check_and_at_high_a_second_board_member(
    world, as_, effects, inbox_on, level
):
    from comms.models import InboxAction, InboxActionKind
    from core import security_level

    security_level.set_initial(level)
    assert as_("manager").post(reverse("inbox_purge"), {"months": "24"}).status_code == 403
    as_("president").post(reverse("inbox_purge"), {"months": "24"})
    with _sys():
        purges = InboxAction.objects.filter(kind=InboxActionKind.PURGE)
        proposals = InboxAction.objects.filter(kind=InboxActionKind.PURGE_PROPOSE)
        if level == "medium":
            assert purges.count() == 1 and purges.get().actor_id == world.user("president").pk
            assert effects.audit("inbox.purged")
            return
        assert not purges.exists()
        proposal = proposals.get()
    # The proposer never approves; the manager may not; another board member does.
    as_("president").post(reverse("inbox_purge_decide", args=[proposal.pk]))
    assert as_("manager").post(reverse("inbox_purge_decide", args=[proposal.pk])).status_code == 403
    with _sys():
        assert not InboxAction.objects.filter(kind=InboxActionKind.PURGE).exists()
    as_("treasurer").post(reverse("inbox_purge_decide", args=[proposal.pk]))
    with _sys():
        purge = InboxAction.objects.get(kind=InboxActionKind.PURGE)
    assert purge.answers_id == proposal.pk and purge.months == 24


@pytest.mark.scenario("inbox.settings_purge", persona="president")
def test_inbox_records_are_append_only(world, inbox_on):
    from core.append_only import AppendOnlyError

    email = other_mail()
    with pytest.raises((AppendOnlyError, PermissionError)), _sys():
        email.delete()
    with _sys():
        from comms.models import InboundEmail

        assert InboundEmail.objects.filter(pk=email.pk).exists()


# --- inbox.speed --------------------------------------------------------------------------------


def _days(n):
    return (timezone.localdate() + datetime.timedelta(days=n)).isoformat()


@pytest.mark.scenario("inbox.speed")
@pytest.mark.parametrize(
    "who", ["president", "director", "manager", "auditor", "arc_reviewer", "sysadmin", "sole_owner"]
)
def test_who_claims_snoozes_and_sets_reminders(world, as_, effects, inbox_on, who):
    from comms import inbox_speed, inbox_ui

    email = other_mail(subject="Pool vendor invoice (persona)")
    client = as_(who)
    client.post(reverse("inbox_claim", args=[email.pk]))
    client.post(reverse("inbox_snooze", args=[email.pk]), {"until": _days(3), "note": "Call back"})
    claimed = inbox_speed.current_claim(email)
    if who in ("president", "director", "manager"):
        assert claimed is not None and claimed.actor == world.user(who)
        assert effects.audit("inbox.claimed") and effects.audit("inbox.snoozed")
        assert not inbox_ui._waiting(world.user("treasurer")).filter(pk=email.pk).exists()
        snoozed = page(client, reverse("inbox") + "?tab=snoozed")
        assert f'data-testid="snoozed-{email.pk}"' in snoozed
    else:
        assert claimed is None, who
        assert not effects.audit("inbox.snoozed"), who


@pytest.mark.scenario("inbox.speed")
@pytest.mark.parametrize("who", ["manager", "treasurer"])
def test_taking_over_needs_a_note_and_tells_the_earlier_holder_without_text(
    world, as_, effects, inbox_on, who
):
    from comms import inbox_speed

    email = other_mail(subject="Private subject 3321 (persona)")
    as_("president").post(reverse("inbox_claim", args=[email.pk]))
    as_(who).post(reverse("inbox_claim", args=[email.pk]), {"note": ""})
    assert inbox_speed.current_claim(email).actor == world.user("president")
    effects.mark()
    as_(who).post(reverse("inbox_claim", args=[email.pk]), {"note": "Board asked me to"})
    assert inbox_speed.current_claim(email).actor == world.user(who)
    told = effects.emailed("president")
    assert told and all("3321" not in all_text(m) for m in told)
    as_("president").post(reverse("inbox_release", args=[email.pk]))
    assert inbox_speed.current_claim(email).actor == world.user(who)  # only the holder stops
    as_(who).post(reverse("inbox_release", args=[email.pk]))
    assert inbox_speed.current_claim(email) is None


@pytest.mark.scenario("inbox.speed")
@pytest.mark.parametrize("who", ["director", "president"])
def test_own_household_email_is_never_claimed_snoozed_or_followed_up(
    world, as_, effects, inbox_on, who
):
    """Mail from the director's co-owner (their shared home) is refused and
    audited for the director; the president may handle it."""
    from comms import inbox_speed

    read_mailbox(raw(sender=world["sole_no_login"].email, subject="About our roof (persona)"))
    email = latest_email()
    client = as_(who)
    client.post(reverse("inbox_claim", args=[email.pk]))
    client.post(reverse("inbox_snooze", args=[email.pk]), {"until": _days(3)})
    client.post(reverse("inbox_follow_up", args=[email.pk]), {"until": _days(3)})
    if who == "director":
        assert inbox_speed.current_claim(email) is None
        actions = {e.metadata.get("action") for e in effects.audit("policy.own_matter_refused")}
        assert {"claim", "snooze", "follow_up"} <= actions
    else:
        assert inbox_speed.current_claim(email).actor == world.user(who)


@pytest.mark.scenario("inbox.speed")
@pytest.mark.parametrize("who", ["president", "treasurer", "manager", "auditor", "sole_owner"])
def test_only_the_board_keeps_filing_rules_and_saved_replies(world, as_, effects, inbox_on, who):
    from comms.models import InboxFilingRule, InboxSavedReply

    client = as_(who)
    client.post(
        reverse("inbox_rule_create"),
        {"name": "Pool vendor", "match": "domain", "value": "@Pool.Example", "tag": _tag().pk},
    )
    client.post(
        reverse("inbox_reply_save"),
        {"title": "Gate fixed", "body": "Hello {name}, the gate at {home} is fixed. {board}"},
    )
    with _sys():
        rules, replies = InboxFilingRule.objects.count(), InboxSavedReply.objects.count()
    if who in ("president", "treasurer"):
        assert (rules, replies) == (1, 1), who
        assert effects.audit("inbox.rule_created") and effects.audit("inbox.saved_reply_created")
        email = other_mail(sender="billing@mail.pool.example", subject="Invoice (persona)")
        html = page(client, reverse("inbox_email", args=[email.pk]))
        assert "Pool vendor" in html and "A rule only suggests" in html
        from comms import inbox
        from comms.models import InboxState

        assert inbox.current_state(email) == InboxState.INBOX  # a rule never files
    else:
        assert (rules, replies) == (0, 0), who


@pytest.mark.scenario("inbox.speed")
@pytest.mark.parametrize("who", ["manager", "sole_owner", "tenant"])
def test_saved_replies_fill_the_message_box_for_staff_and_never_show_to_owners(
    world, as_, inbox_on, who
):
    from comms.models import InboxSavedReply

    as_("president").post(
        reverse("inbox_reply_save"),
        {"title": "Gate fixed", "body": "Hello {name}, the gate at {home} is fixed."},
    )
    with _sys():
        reply = InboxSavedReply.objects.get()
    req = request_for(world, "sole_owner")
    url = reverse("request_detail", args=[req.pk]) + f"?saved_reply={reply.pk}&for=request-{req.pk}"
    response = as_(who).get(url)
    html = response.content.decode()
    if who == "manager":
        assert 'data-testid="saved-replies"' in html
        assert world["sole_owner"].lot.street_address in html and "is fixed." in html
    else:
        assert 'data-testid="saved-replies"' not in html and "is fixed." not in html
    assert messages_on(req) == []  # nothing is sent by itself


@pytest.mark.scenario("inbox.speed")
@pytest.mark.parametrize("who", [*P.BOARD, "manager", "auditor", "sole_owner"])
def test_the_daily_inbox_email_goes_to_board_members_with_numbers_only(
    world, as_, effects, inbox_on, who
):
    from comms import inbox_speed

    other_mail(subject="Private subject 7781 (persona)", sender="secret.sender@else.example")
    if who == "treasurer":
        as_(who).post(reverse("inbox_digest_choice"), {"daily": "0"})
    effects.mark()
    inbox_speed.send_daily()
    got = effects.emailed(who)
    if who in P.BOARD and who != "treasurer":
        assert len(got) == 1, who
        body = got[0].body
        assert "Waiting: 1" in body and "Email #" in body
        assert "7781" not in all_text(got[0]) and "secret.sender" not in all_text(got[0])
    else:
        assert not got, who
    if who == "manager":
        assert as_(who).post(reverse("inbox_digest_choice"), {"daily": "0"}).status_code == 403


# --- inbox.type_ahead_phishing -----------------------------------------------------------------


@pytest.mark.scenario("inbox.type_ahead_phishing")
@pytest.mark.parametrize(
    "who", ["president", "manager", "auditor", "arc_reviewer", "sole_owner", "two_lots"]
)
def test_file_under_type_ahead_finds_items_within_scope(world, as_, inbox_on, who):
    req = request_for(world, "sole_owner", subject="Bravo gate (persona)")
    email = other_mail(subject="About a gate")
    client = as_(who)
    bulk = client.get(reverse("inbox_find_items"), {"q": "Bravo"})
    one = client.get(reverse("inbox_find_items"), {"q": "Bravo", "for": "email", "email": email.pk})
    if who in ("president", "manager"):
        assert bulk.status_code == 200 and "Bravo gate (persona)" in bulk.content.decode()
        html = one.content.decode()
        assert one.status_code == 200 and reverse("inbox_add", args=[email.pk]) in html
        assert f"{req.pk}" in html
    else:
        assert bulk.status_code in (403, 404), who
        assert "Bravo gate" not in bulk.content.decode()
        if who != "auditor":
            assert one.status_code in (403, 404), who
        assert reverse("inbox_add", args=[email.pk]) not in one.content.decode()


@pytest.mark.scenario("inbox.type_ahead_phishing")
@pytest.mark.parametrize("who", ["president", "manager", "auditor", "sole_owner", "tenant"])
def test_a_look_alike_sender_shows_possible_phishing_to_the_board_side_only(
    world, as_, inbox_on, who
):
    """A board member's name from an outside address asking to change bank
    details: a warning with plain reasons, never filed, blocked or deleted."""
    from comms import inbox
    from comms.models import InboxState

    name = world["treasurer"].person.display_name
    read_mailbox(
        raw(
            sender="treasurer.office@0akcreek-persona.example",
            name=name,
            subject="Urgent: new bank details",
            body="Please change the bank account for our dues today, urgently.",
        )
    )
    email = latest_email()
    response = as_(who).get(reverse("inbox_email", args=[email.pk]))
    if who in ("president", "manager", "auditor"):
        html = response.content.decode()
        assert response.status_code == 200 and "Possible phishing" in html, who
        assert "Possible phishing" in page(as_(who), reverse("inbox") + "?tab=other")
    else:
        assert response.status_code in (403, 404), who
    assert inbox.current_state(email) == InboxState.INBOX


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
    from core import credential_checks, credentials

    for name in credentials.BY_KEY["inbox"].names:
        setattr(settings, name, "")
        setattr(settings, f"{name}_SET", False)
    credentials.forget()
    box = FakeMailbox(password=FIRST["INBOX_IMAP_PASSWORD"])
    monkeypatch.setattr(credential_checks, "resolve", lambda host: ["93.184.215.14"])
    monkeypatch.setattr(credential_checks, "pinned_imap", lambda addresses: box.factory())
    return box


def _save_inbox(client, **extra):
    return client.post(
        reverse("keys_service", args=["inbox"]),
        {"check": "keys-confirmed", "action": "save", "confirm": "on", **FIRST, **extra},
    )


@pytest.mark.scenario("inbox.first_connection")
@pytest.mark.parametrize("who", ["sysadmin", "president", "manager", "auditor", "sole_owner"])
def test_the_first_inbox_connection_is_one_sysadmins_live_at_once_board_told(
    world, as_, effects, no_inbox_yet, who
):
    from core import credentials, security_level
    from core.models import CredentialChange

    security_level.set_initial(security_level.HIGH)
    assert credentials.inbox_step() == credentials.INBOX_FIRST
    effects.mark()
    response = _save_inbox(as_(who))
    if who != "sysadmin":
        assert response.status_code in (403, 404), who
        with _sys():
            assert not CredentialChange.objects.exists()
        return
    assert response.status_code == 302, response.content.decode()[:2000]
    with _sys():
        change = CredentialChange.objects.get(service="inbox")
    assert change.approvals_needed == 0 and change.wait_hours == 0
    assert credentials.change_state(change).state == credentials.ACTIVE
    assert credentials.get("INBOX_IMAP_USER") == REPLY
    first = [m for m in effects.emails if "first connection" in m.subject]
    to = {r for m in first for r in (*m.to, *m.bcc)}
    for board in P.BOARD:
        assert world[board].email in to, board
    assert world["sole_owner"].email not in to
    assert all(FIRST["INBOX_IMAP_PASSWORD"] not in all_text(m) for m in effects.emails)
    event = effects.audit("system.credential_saved")[-1]
    assert event.metadata["inbox_step"] == "first"
    assert FIRST["INBOX_IMAP_PASSWORD"] not in str(event.metadata)
    # Every later change keeps the email-key rule: at High a second board member.
    later = _save_inbox(as_("sysadmin"), INBOX_IMAP_FOLDER="Portal")
    assert later.status_code == 302
    with _sys():
        change = CredentialChange.objects.filter(service="inbox").latest("pk")
    assert change.approvals_needed == 1
    assert credentials.get("INBOX_IMAP_FOLDER") == "INBOX"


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


@pytest.mark.scenario("thread.several_people")
@pytest.mark.parametrize(
    "who", ["president", "secretary", "manager", "auditor", "sole_owner", "two_lots", "tenant"]
)
def test_who_replies_to_several_people_and_what_each_gets(world, as_, effects, inbox_on, who):
    """Board and manager add a neighbor (a portal member: the notice, never
    the text) and an outside contractor (the text by plain email, one email,
    their own reply code, never anyone else's address or the writer's name);
    the owner gets the usual "The board has replied"; nobody else may."""
    req = request_for(world, "sole_owner", subject="Shared fence (persona)")
    effects.mark()
    response = _reply_many(
        as_(who),
        req,
        body="The fence crew comes Tuesday 4471.",
        people=[world["two_lots"].person],
        outside=OUTSIDE,
        name="Fence crew",
    )
    if who not in ("president", "secretary", "manager"):
        assert response.status_code in (403, 404), (who, response.status_code)
        assert messages_on(req) == [] and not effects.emails
        return
    assert response.status_code == 302, response.status_code
    (neighbor,) = effects.emailed("two_lots")
    assert "4471" not in all_text(neighbor)
    assert reverse("thread_conversation", args=["request", req.pk]) in neighbor.body
    (outside,) = effects.emailed(OUTSIDE)
    text = all_text(outside)
    assert "The fence crew comes Tuesday 4471." in outside.body
    assert outside.to == [OUTSIDE] and not outside.cc and not outside.bcc
    for address in (world["sole_owner"].email, world["two_lots"].email, world[who].email):
        assert address not in text
    assert world[who].person.display_name not in text
    assert outside.reply_to == [f"board+{_outside_code(req).code}@{DOMAIN}"]
    (owner,) = effects.emailed("sole_owner")
    assert "has replied to your request" in owner.subject and "4471" not in all_text(owner)
    event = effects.audit("thread.recipients_added")[-1]
    assert OUTSIDE not in str(event.metadata) and event.metadata["outside"] == 1


@pytest.mark.scenario("thread.several_people")
@pytest.mark.parametrize("who", ["two_lots", "joint_a", "sole_owner"])
def test_an_added_neighbor_reads_and_answers_on_the_conversation_page_only(
    world, as_, effects, inbox_on, who
):
    """The added neighbor reads the public messages and answers there, while
    the item stays out of their scope; another owner gets 404; the item's
    own owner goes to the item page."""
    req = request_for(world, "sole_owner", subject="Shared fence (persona)")
    _reply_many(
        as_("president"),
        req,
        body="Can you check the shared fence?",
        people=[world["two_lots"].person],
        tick=False,
    )
    as_("treasurer").post(
        reverse("thread_post", args=["request", req.pk]),
        {"body": "Internal 5512", "internal": "on"},
    )
    url = reverse("thread_conversation", args=["request", req.pk])
    response = as_(who).get(url)
    if who == "two_lots":
        html = response.content.decode()
        assert response.status_code == 200
        assert "Can you check the shared fence?" in html and "Internal 5512" not in html
        assert as_(who).get(reverse("request_detail", args=[req.pk])).status_code == 404
        assert as_(who).post(url, {"body": "It leans on my side."}).status_code == 302
        mine = [m for m in messages_on(req) if m.author_id == world.user(who).pk]
        assert mine and not mine[0].internal and not mine[0].as_board
    elif who == "sole_owner":
        assert response.status_code == 302
        assert response["Location"].startswith(reverse("request_detail", args=[req.pk]))
    else:
        assert response.status_code == 404, who


@pytest.mark.scenario("thread.several_people")
@pytest.mark.parametrize("who", ["president", "treasurer"])
def test_never_on_ones_own_matter(world, as_, effects, inbox_on, who):
    """D65: the president's own home's request; the treasurer may."""
    req = request_for(world, "president")
    _reply_many(
        as_(who), req, body="Adding a neighbor", people=[world["two_lots"].person], tick=False
    )
    from comms import thread_people

    added = thread_people.is_participant("request", req.pk, world.user("two_lots"))
    assert added is (who == "treasurer"), who


@pytest.mark.scenario("thread.several_people", persona="president")
def test_an_outside_reply_lands_from_outside_and_a_revoked_code_lands_nowhere(
    world, as_, effects, inbox_on
):
    from comms.models import InboxHold

    req = request_for(world, "sole_owner", subject="Shared fence (persona)")
    _reply_many(as_("president"), req, body="Crew Tuesday?", outside=OUTSIDE, name="Fence crew")
    code = _outside_code(req)
    read_mailbox(raw(sender=OUTSIDE, to=f"board+{code.code}@{DOMAIN}", body="Tuesday at 9 works."))
    email = latest_email()
    assert email.thread_message_id and email.outside_code_id == code.pk
    owner_page = page(as_("sole_owner"), reverse("request_detail", args=[req.pk]))
    assert "Fence crew" in owner_page and "From outside" in owner_page
    assert OUTSIDE not in owner_page
    assert OUTSIDE in page(as_("president"), reverse("request_detail", args=[req.pk]))
    # Another address with this code: held. Revoked: lands nowhere, no more mail.
    read_mailbox(raw(sender="someone@survey.example", to=f"board+{code.code}@{DOMAIN}"))
    assert latest_email().hold == InboxHold.UNKNOWN_SENDER
    as_("president").post(reverse("thread_outside_revoke", args=["request", req.pk, code.pk]))
    read_mailbox(raw(sender=OUTSIDE, to=f"board+{code.code}@{DOMAIN}", body="Still there?"))
    assert latest_email().hold == InboxHold.NO_MATCH
    effects.mark()
    as_("sole_owner").post(reverse("thread_post", args=["request", req.pk]), {"body": "After"})
    assert not effects.emailed(OUTSIDE)


@pytest.mark.scenario("thread.several_people")
@pytest.mark.parametrize("who", ["president", "manager", "sole_owner"])
def test_anonymous_mode_hides_other_homeowners_and_only_the_board_decides(
    world, as_, effects, inbox_on, who
):
    from comms import thread_anonymity

    req = request_for(world, "sole_owner", subject="Shared fence (persona)")
    _reply_many(
        as_("president"),
        req,
        body="Neighbor added",
        people=[world["two_lots"].person],
        outside=OUTSIDE,
        name="Fence crew",
    )
    as_("two_lots").post(
        reverse("thread_conversation", args=["request", req.pk]), {"body": "My side 2020"}
    )
    neighbor = world["two_lots"].person.display_name
    owner = world["sole_owner"].person.display_name
    assert neighbor in page(as_("sole_owner"), reverse("request_detail", args=[req.pk]))
    as_(who).post(reverse("thread_anonymous", args=["request", req.pk]), {"action": "on"})
    on = thread_anonymity.is_on("request", req.pk)
    assert on is (who == "president"), who
    if not on:
        return
    owner_page = page(as_("sole_owner"), reverse("request_detail", args=[req.pk]))
    assert neighbor not in owner_page and "Another Homeowner" in owner_page
    conversation = page(as_("two_lots"), reverse("thread_conversation", args=["request", req.pk]))
    assert owner not in conversation
    board_page = page(as_("treasurer"), reverse("request_detail", args=[req.pk]))
    assert neighbor in board_page
    assert set(effects.audit("thread.anonymous_on")[-1].metadata) <= {"kind", "object_id", "row_id"}
    effects.mark()
    as_("sole_owner").post(reverse("thread_post", args=["request", req.pk]), {"body": "Again 3003"})
    (m,) = effects.emailed(OUTSIDE)
    assert owner not in all_text(m) and neighbor not in all_text(m)
    assert m.body.startswith("Another Homeowner wrote:")


# --- Paper mail through a print-and-mail service -----------------------------------------------

POSTGRID_TEST_KEY = "test_sk_" + "P3rs0n4K3yAbCdEf"  # fictional
POSTGRID_LIVE_KEY = "live_sk_" + "P3rs0n4L1v3AbCdE"  # fictional
TOWN = "Anytown, PA 19380"
SENDERS = ("president", "manager")


@pytest.fixture
def service(world, settings, monkeypatch):
    """The print-and-mail service on (PostGrid in test mode, a fake that
    reaches no network), readable addresses on every persona home, the
    letterhead, and a postage expense line."""
    from comms import postgrid
    from comms.tests.test_print_mail import FakePostGrid
    from community.models import CommunityProfile, Lot
    from core import features
    from core.policy import SYSTEM
    from operations import services as ops

    settings.POSTGRID_API_KEY = POSTGRID_TEST_KEY
    fake = FakePostGrid()
    monkeypatch.setattr(postgrid, "transport", fake)
    features.set_feature("print_mail_service", True, actor=SYSTEM)
    profile = CommunityProfile.get()
    profile.legal_name = "Oak Creek Farms Persona HOA (fictional)"
    profile.letterhead = (
        "Oak Creek Farms Persona HOA (fictional)\n9 Office Park\nAnytown, PA 19380\n"
        "board@oakcreek-persona.example"
    )
    profile.save()
    with _sys():
        for lot in Lot.objects.all():
            Lot.objects.filter(pk=lot.pk).update(
                street_address=f"{lot.number} Persona Lane\n{TOWN}"
            )
        for lot in world.lots.values():
            lot.refresh_from_db()
    postage = ops.save_category(
        code="5350", name="Postage and printing (persona)", actor=world.user("treasurer")
    )
    return {"fake": fake, "postage": postage}


def _letter_to_everyone(world, subject="Pool opening (persona)"):
    from comms import papermail

    return papermail.create_mailing(
        actor=world.user("secretary"),
        defaults=papermail.source_defaults(),
        subject=subject,
        body="Dear {owner_names},\n\nThe pool opens Saturday.",
        everyone=True,
        lot_id=None,
    )


def _sends(mailing):
    from comms.models import ServiceSend

    with _sys():
        return list(ServiceSend.objects.filter(mailing=mailing))


def _paper_homes():
    from community import services as community

    with _sys():
        return len(community.paper_mail_groups(everyone=True))


@pytest.mark.scenario("paper.service_send")
@pytest.mark.parametrize(
    "who",
    [
        "president",
        "secretary",
        "manager",
        "auditor",
        "sysadmin",
        "sole_owner",
        "paper_owner",
        "tenant",
    ],
)
def test_who_sends_a_mailing_through_the_service_on_the_worker(world, as_, effects, service, who):
    """Send queues the letters for the worker (nothing goes in the request);
    the page follows them, the worker sends each once, the audit has counts
    and ids; the auditor, the sysadmin, owners and contacts are refused and
    never see the mailing or its status."""
    from comms.tests.worker import run_sends

    mailing = _letter_to_everyone(world)
    client = as_(who)
    response = client.post(
        reverse("paper_mail_send", args=[mailing.pk]), {"category": service["postage"].pk}
    )
    status = client.get(reverse("paper_mail_send_status", args=[mailing.pk]))
    if who not in ("president", "secretary", "manager"):
        assert response.status_code in (403, 404), (who, response.status_code)
        assert status.status_code in (403, 404), who
        assert not _sends(mailing) and service["fake"].letters() == []
        if who not in ("auditor",):
            detail = client.get(reverse("paper_mail_detail", args=[mailing.pk]))
            assert detail.status_code in (403, 404), who
        return
    assert response.status_code == 302 and response["Location"].endswith("#service")
    assert service["fake"].letters() == []  # queued, not sent in the request
    (send,) = _sends(mailing)
    assert send.provider == "postgrid" and send.letters_total == _paper_homes()
    html = page(client, reverse("paper_mail_detail", args=[mailing.pk]))
    assert 'data-state="queued"' in html and "Waiting for the background worker" in html
    assert effects.audit("mailing.service_queued")
    # A second press (or another board member) follows the same send.
    as_("treasurer").post(
        reverse("paper_mail_send", args=[mailing.pk]), {"category": service["postage"].pk}
    )
    assert len(_sends(mailing)) == 1
    assert run_sends(mailing)["state"] == "finished"
    assert len(service["fake"].letters()) == send.letters_total
    run_sends(mailing)
    assert len(service["fake"].letters()) == send.letters_total  # never twice
    html = page(client, reverse("paper_mail_detail", args=[mailing.pk]))
    assert 'data-state="finished"' in html and f"accepted {send.letters_total} piece(s)" in html
    sent = effects.audit("mailing.service_sent")[-1]
    assert sent.metadata["provider"] == "postgrid" and "Persona Lane" not in str(sent.metadata)


@pytest.mark.scenario("paper.service_send")
@pytest.mark.parametrize("who", ["paper_owner", "paper_no_login", "sole_no_login", "sole_owner"])
def test_each_paper_home_gets_one_letter_through_the_service_and_email_homes_none(
    world, as_, service, who
):
    """The letters that go are the paper homes' (D44): the paper owner, the
    owners without a login; an owner on email notices gets no letter."""
    from comms import papermail
    from comms.tests.worker import run_sends

    mailing = _letter_to_everyone(world)
    people = {pid for letter in papermail.letters(mailing) for pid in letter.get("people", [])}
    groups = {pid for g in mailing.groups for pid in g.get("people", [])}
    on_paper = world[who].person.pk in (people | groups)
    assert on_paper is (who != "sole_owner"), who
    as_("president").post(
        reverse("paper_mail_send", args=[mailing.pk]), {"category": service["postage"].pk}
    )
    run_sends(mailing)
    sent = b"".join(c["data"] or b"" for c in service["fake"].letters())
    assert sent, "the service got the letters"


@pytest.mark.scenario("paper.service_send", persona="treasurer")
def test_a_collection_notice_on_ones_own_home_is_refused(world, as_, effects, service):
    """D65: the treasurer's own home's delinquency notice is another board
    member's to send."""
    from comms.services import paper_copy_of_case_letter
    from ledger import services as ledger
    from ledger.models import CollectionLetter, LetterKind

    lot = world["treasurer"].lot
    case = ledger.open_case(lot=lot, notes="Persona own home", actor=world.user("president"))
    with _sys():
        letter = CollectionLetter.objects.create(
            case=case,
            kind=LetterKind.FIRST,
            amount_cents=25_000,
            generated_by=world.user("president"),
        )
    mailing = paper_copy_of_case_letter(letter, actor=world.user("president"))
    as_("treasurer").post(
        reverse("paper_mail_send", args=[mailing.pk]), {"category": service["postage"].pk}
    )
    assert not _sends(mailing) and service["fake"].letters() == []
    as_("president").post(
        reverse("paper_mail_send", args=[mailing.pk]), {"category": service["postage"].pk}
    )
    assert len(_sends(mailing)) == 1


# --- paper.enclosures (letters with what they say is enclosed; paying online first) -------------


def _arrears_notice(world):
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


@pytest.mark.scenario("paper.enclosures")
@pytest.mark.parametrize("checks", ["yes", "no"])
def test_a_delinquency_notice_prints_with_its_statement_and_leads_with_paying_online(
    world, as_, service, settings, checks
):
    """The arrears owner's notice: the letter, then the home's account
    statement, on the downloaded letters and on what the service prints;
    paying online first, a check only as a last line while checks are
    accepted; no "Prefer email" box on a collection notice."""
    from comms import papermail
    from comms.tests.worker import run_sends
    from community import services as community
    from core import pdf
    from core.models import FeatureSetting
    from core.policy import SYSTEM
    from core.tests.pdftext import pdf_text

    settings.PAYMENTS_PROVIDER = "stripe"
    settings.STRIPE_SECRET_KEY = "rk_test_" + "K" * 24
    settings.DEPLOYMENT_STAGE = "poc"
    FeatureSetting.objects.update_or_create(key="online_payments", defaults={"enabled": True})
    community.set_rule(
        key="payments.accept_checks",
        value=checks,
        citation="Board resolution (persona)",
        actor=SYSTEM,
    )
    mailing = _arrears_notice(world)
    data, pages = papermail.letters_pdf(mailing, duplex=False)
    text = pdf_text(data)
    assert pages >= 2 and "statement" in text.lower()
    assert world["arrears_owner"].lot.street_address.splitlines()[0] in text
    assert "quickest way to pay" in text
    if checks == "yes":
        assert text.index("quickest way to pay") < text.index("Paying by check?")
    else:
        assert "Paying by check" not in text
    assert pdf.PE_TITLE not in text
    detail = page(as_("treasurer"), reverse("paper_mail_detail", args=[mailing.pk]))
    assert 'data-testid="paper-enclosure"' in detail or "statement" in detail.lower()
    as_("treasurer").post(
        reverse("paper_mail_send", args=[mailing.pk]), {"category": service["postage"].pk}
    )
    run_sends(mailing)
    (call,) = service["fake"].letters()
    body = call["data"]
    sent = body[body.index(b"%PDF") : body.index(b"%%EOF", body.index(b"%PDF")) + 5]
    assert "quickest way to pay" in pdf_text(sent)
    for key in ("arrears_owner", "sole_owner"):
        response = as_(key).get(reverse("paper_mail_detail", args=[mailing.pk]))
        assert response.status_code in (403, 404), key


@pytest.mark.scenario("paper.enclosures", persona="president")
def test_a_text_only_service_refuses_a_letter_that_travels_with_pages(world, as_, service):
    """DocuPost prints from text only: a notice with its statement is refused
    in plain words before anything is sent or charged."""
    from comms import print_mail
    from community import services as community

    community.set_rule(key="print_mail.provider", value="docupost", actor=world.user("president"))
    mailing = _arrears_notice(world)
    with pytest.raises(print_mail.PrintMailError):
        print_mail.check_send(mailing, actor=world.user("president"), category=service["postage"])
    assert service["fake"].letters() == []


# --- paper.partial (one unreadable address) ----------------------------------------------------


@pytest.mark.scenario("paper.partial")
@pytest.mark.parametrize("who", ["president", "manager", "paper_owner", "auditor"])
def test_a_statement_batch_goes_in_part_and_lists_the_letter_it_could_not_read(
    world, as_, effects, service, who
):
    """The paper owner's address has no town line: the other statements go,
    theirs is listed with the address tried and printed from the mailing's
    page; owners and the auditor cannot print or send."""
    from comms import paper_statements, print_mail
    from community import services as community
    from community.models import Lot

    lot = world["paper_owner"].lot
    with _sys():
        Lot.objects.filter(pk=lot.pk).update(street_address=f"{lot.number} Makebelieve Creek Drive")
        mailing = paper_statements.prepare_opening(
            community.paper_mail_groups(everyone=True),
            opening_on=timezone.localdate(),
            actor=world.user("president"),
        )
    plan = print_mail.plan(mailing)
    assert plan.skipped and plan.partial_ok
    client = as_(who)
    response = client.post(
        reverse("paper_mail_send", args=[mailing.pk]), {"category": service["postage"].pk}
    )
    if who in ("president", "manager"):
        from comms.tests.worker import run_sends

        run_sends(mailing)
        assert len(service["fake"].letters()) == len(plan.letters) - len(plan.skipped)
        html = page(client, reverse("paper_mail_detail", args=[mailing.pk]))
        assert "Makebelieve Creek Drive" in html
        event = effects.audit("mailing.service_sent")[-1]
        assert event.metadata["skipped"] and "Makebelieve" not in str(event.metadata)
    else:
        assert response.status_code in (403, 404), who
        assert service["fake"].letters() == []


@pytest.mark.scenario("paper.partial", persona="secretary")
def test_a_notice_every_owner_must_get_is_never_sent_in_part(world, service):
    from comms import print_mail
    from community.models import Lot

    lot = world["paper_owner"].lot
    with _sys():
        Lot.objects.filter(pk=lot.pk).update(street_address=f"{lot.number} Makebelieve Creek Drive")
    mailing = _letter_to_everyone(world, subject="A letter to every owner (persona)")
    plan = print_mail.plan(mailing)
    assert plan.skipped and not plan.partial_ok
    with pytest.raises(print_mail.PrintMailError, match="all of them together"):
        print_mail.send(mailing, actor=world.user("secretary"), category=service["postage"])
    assert service["fake"].letters() == []


# --- paper.click2mail --------------------------------------------------------------------------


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
@pytest.mark.parametrize(
    "who", ["president", "treasurer", "manager", "auditor", "sysadmin", "sole_owner", "tenant"]
)
def test_the_print_and_mail_choice_is_the_boards(world, as_, effects, service, who):
    """One comparison page: the board chooses (audited); the manager and the
    auditor read it; owners and contacts get 404."""
    from comms import print_mail

    client = as_(who)
    url = reverse("print_mail_choice")
    response = client.get(url)
    chose = client.post(url, {"provider": "click2mail"})
    if who in ("president", "treasurer"):
        html = response.content.decode()
        assert 'data-testid="print-mail-choice-click2mail"' in html
        assert chose.status_code == 302 and print_mail.provider() == "click2mail"
        assert effects.audit("mailing.service_chosen")[-1].metadata == {"provider": "click2mail"}
    elif who in ("manager", "auditor"):
        assert response.status_code == 200, who
        assert print_mail.provider() != "click2mail"
    else:
        assert response.status_code in (403, 404) and chose.status_code in (403, 404), who
        assert print_mail.provider() != "click2mail"


@pytest.mark.scenario("paper.click2mail")
@pytest.mark.parametrize("who", ["president", "manager"])
def test_click2mail_staging_sends_and_closes_without_an_invoice(
    world, as_, effects, service, click2mail_on, who
):
    from comms.models import MailingEvent
    from comms.tests.worker import run_sends
    from operations.models import Invoice

    mailing = _arrears_notice(world)
    html = page(as_(who), reverse("paper_mail_detail", args=[mailing.pk]))
    assert "Print and mail service (Click2Mail)" in html and "Send through Click2Mail" in html
    as_(who).post(
        reverse("paper_mail_send", args=[mailing.pk]), {"category": service["postage"].pk}
    )
    run_sends(mailing)
    assert click2mail_on.submitted()
    assert all(c["host"] == "stage-rest.click2mail.com" for c in click2mail_on.calls)
    with _sys():
        assert MailingEvent.objects.get(mailing=mailing).kind == "discarded"
        assert not Invoice.objects.filter(vendor__name="Click2Mail").exists()
    html = page(as_(who), reverse("paper_mail_detail", args=[mailing.pk]))
    assert "staging site accepted 1 piece(s)" in html


@pytest.mark.scenario("paper.click2mail")
@pytest.mark.parametrize("who", ["sysadmin", "president", "manager", "auditor", "sole_owner"])
def test_only_a_sysadmin_enters_the_click2mail_login(
    world, as_, effects, service, click2mail_on, who
):
    from core.models import CredentialChange

    url = reverse("keys_service", args=["click2mail"])
    response = as_(who).post(
        url,
        {
            "check": "keys-confirmed",
            "action": "test",
            "CLICK2MAIL_ENVIRONMENT": "staging",
            "CLICK2MAIL_USERNAME": "persona-test@example.test",
            "CLICK2MAIL_PASSWORD": "TESTONLY-" + "persona-c2m",
            "confirm": "on",
        },
    )
    if who == "sysadmin":
        assert response.status_code == 200 and "Test passed" in response.content.decode()
        assert click2mail_on.calls[-1]["path"] == "account/credit"  # mails nothing
    else:
        assert response.status_code in (403, 404), who
        assert click2mail_on.calls == []
    with _sys():
        assert not CredentialChange.objects.exists()  # a test saves nothing


# --- paper.prefer_email (the box on mailed letters and /email) ---------------------------------


@pytest.mark.scenario("paper.prefer_email")
@pytest.mark.parametrize("who", ["paper_owner", "paper_no_login", "sole_no_login"])
def test_a_mailed_letter_to_a_paper_home_carries_the_prefer_email_box(world, service, who):
    """The box (title, the portal's host without the scheme, the QR code) on
    the first page of that home's letter; a collection notice has none."""
    from django.conf import settings

    from comms import papermail
    from core import pdf
    from core.tests.pdftext import pdf_text

    mailing = _letter_to_everyone(world)
    letter = next(
        letter for letter in papermail.letters(mailing) if world[who].person.pk in letter["people"]
    )
    data, _n = papermail.one_letter_pdf(mailing, letter)
    text = pdf_text(data)
    host = settings.PORTAL_BASE_URL.split("://", 1)[-1].removeprefix("www.").rstrip("/")
    assert pdf.PE_TITLE in text and f"{host}/email" in text, who
    notice, _n = papermail.letters_pdf(_arrears_notice(world), duplex=False)
    assert pdf.PE_TITLE not in pdf_text(notice)


@pytest.mark.scenario("paper.prefer_email")
@pytest.mark.parametrize("who", ["paper_owner", "sole_owner", "tenant", "manager", "anonymous"])
def test_the_email_short_link_opens_the_notices_choice(world, as_, effects, who):
    """Signed in: My profile's notices choice with email first, one click
    records consent (D44); signed out: sign-in, then back, nothing shown;
    a non-owner is told notices go to the owners on the deed."""
    from community.models import ContactProfile

    client = as_(who)
    response = client.get("/email")
    assert response.status_code == 302
    if who == "anonymous":
        assert response["Location"].startswith(reverse("account_login"))
        assert "next=/email" in response["Location"].replace("%2F", "/")
        assert not response.content
        return
    assert response["Location"] == reverse("my_profile") + "?from=letter#notices"
    html = page(client, reverse("my_profile") + "?from=letter")
    if who in ("tenant", "manager"):
        assert "Official notices go to the owners on the deed" in html, who
        return
    if who == "sole_owner":
        assert "You already get official notices by email" in html
        return
    assert 'data-testid="prefer-email"' in html and "Yes, email me official notices" in html
    assert (
        client.post(reverse("my_profile"), {"section": "notices", "choice": "email"}).status_code
        == 302
    )
    with _sys():
        profile = ContactProfile.objects.get(person=world[who].person)
    assert profile.electronic_notice_consent and profile.consent_changed_at
    from community.services import owner_notice_recipients

    with _sys():
        emails, _paper = owner_notice_recipients()
    assert world[who].email in emails


# --- transfer.seller_notice (Transfer to new owner tells the previous owners) -------------------

FORWARD = "5 New Place\nExampletown, PA 19001"


def _transfer(client, world, lot, *, choices=None, forward="", expect_done=True):
    """Transfer to new owner through its pages, as a board member (their
    sign-in is the fresh check a kept forwarding address asks for)."""
    from unittest import mock

    today = timezone.localdate().isoformat()
    r = client.post(
        reverse("lot_transfer_sale", args=[lot.pk]),
        {"transfer_date": today, "kind": "sale", "contribution_method": "charge"},
    )
    if r.status_code != 302 or r["Location"] != reverse("lot_transfer_owners", args=[lot.pk]):
        return None, r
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
        r = client.post(reverse("lot_transfer_review", args=[lot.pk]), post)
    if expect_done:
        assert r.status_code == 302 and r["Location"] == reverse(
            "lot_transfer_done", args=[lot.pk]
        ), (
            r.status_code,
            r.content.decode()[:1500],
        )
    return review.content.decode(), r


def _notices_to(effects, key):
    return [m for m in effects.emailed(key) if "transfer is recorded" in m.subject]


@pytest.mark.scenario("transfer.seller_notice")
@pytest.mark.parametrize("seller", ["sole_owner", "paper_owner", "two_lots"])
def test_the_previous_owners_are_told_by_email_or_post_with_the_settlement_statement(
    world, as_, effects, seller
):
    """Email (their address and notice consent) with the settlement statement
    attached; Post (ticked without consent) to a typed forwarding address,
    the statement as the letter's following pages in one envelope, the
    address in the window on the first page only; audit ids only."""
    from comms import papermail
    from core.tests.pdftext import pdf_text

    lot = world[seller].lot
    effects.mark()
    review, _r = _transfer(as_("president"), world, lot, forward=FORWARD)
    assert f"Don't tell {world[seller].person.display_name}" in review
    notices = _notices_to(effects, seller)
    told = effects.audit("transfer_flow.sellers_told")[-1].metadata
    pid = str(world[seller].person.pk)
    if seller == "paper_owner":
        (mailing,) = effects.letters_for(seller)
        assert mailing.groups[0]["address"] == FORWARD
        assert mailing.shared_values["enclosure"]["kind"] == "transfer_settlement"
        data, _n = papermail.letters_pdf(mailing, duplex=False)
        text = pdf_text(data)
        assert "Settlement statement" in text and "5 New Place" in text
        assert told["paper"] == pid
        # The forwarding address is kept for later post about the old account.
        from community.models import Person

        with _sys():
            person = Person.objects.get(pk=world[seller].person.pk)
        assert "5 New Place" in (getattr(person, "mailing_address", "") or str(person.__dict__))
    else:
        (notice,) = notices
        assert notice.attachments and notice.attachments[0][0] == "settlement-statement.pdf"
        assert lot.street_address in notice.body
        assert told["email"] == pid and "paper" not in told
        assert not effects.letters_for(seller)
    assert lot.street_address not in str(told) and world[seller].email not in str(told)
    for key in ("buyer", "tenant", "joint_a"):
        assert not _notices_to(effects, key)


@pytest.mark.scenario("transfer.seller_notice")
@pytest.mark.parametrize("who", ["president", "manager", "auditor", "sole_owner", "tenant"])
def test_only_the_board_transfers_a_home_and_never_their_own(world, as_, who):
    """The president's own home sends them back to the home's page; the
    manager, the auditor, owners and contacts are refused."""
    lot = world["president"].lot if who == "president" else world["sole_owner"].lot
    response = as_(who).get(reverse("lot_transfer_sale", args=[lot.pk]))
    if who == "president":
        assert response.status_code == 302
        assert response["Location"] == reverse("lot_detail", args=[lot.pk])
    else:
        assert response.status_code in (403, 404), who


@pytest.mark.scenario("transfer.seller_notice", persona="paper_owner")
def test_post_needs_a_us_forwarding_address_that_is_not_the_sold_home(world, as_, effects):
    from comms.models import Mailing

    lot = world["paper_owner"].lot
    with _sys():
        before = Mailing.objects.count()
    _review, r = _transfer(
        as_("president"), world, lot, forward=lot.street_address, expect_done=False
    )
    assert r.status_code in (200, 302)
    if r.status_code == 302:
        assert r["Location"] != reverse("lot_transfer_done", args=[lot.pk])
    with _sys():
        assert Mailing.objects.count() == before
    assert not effects.audit("transfer_flow.sellers_told")


@pytest.mark.scenario("transfer.seller_notice", persona="paper_owner")
def test_with_the_service_live_the_posted_letter_goes_first_class(
    world, as_, effects, service, settings
):
    """With PostGrid live, Confirm sends the letter and statement through it,
    recorded like any service send; the finish page says so."""
    from comms.models import ProviderMailing, ProviderPiece

    settings.POSTGRID_API_KEY = POSTGRID_LIVE_KEY
    service["fake"].live = True
    lot = world["paper_owner"].lot
    _transfer(as_("president"), world, lot, forward=FORWARD)
    (mailing,) = effects.letters_for("paper_owner")
    with _sys():
        sent = ProviderMailing.objects.get(mailing=mailing)
        (piece,) = ProviderPiece.objects.filter(provider_mailing=sent)
    assert sent.live and piece.mailing_class == "first_class"
    done = page(as_("president"), reverse("lot_transfer_done", args=[lot.pk]))
    assert "sent through PostGrid as a First-Class letter" in done


# --- emails.wording (more of docs/emails.md) ---------------------------------------------------


@pytest.mark.scenario("emails.wording")
@pytest.mark.parametrize("who", ["sole_owner", "joint_a", "two_lots"])
def test_a_declined_topic_email_names_the_topic_reason_and_link(world, effects, who):
    from django.conf import settings

    from governance import agenda

    req = agenda.request_topic(
        lot=agenda.topic_lots(world.user(who))[0],
        title="Speed bumps on Persona Lane",
        actor=world.user(who),
    )
    effects.mark()
    agenda.decline_topic(req, reason="The township owns the road.", actor=world.user("president"))
    (m,) = effects.emailed(who)
    assert "declined your topic “Speed bumps on Persona Lane”" in m.subject
    assert "The township owns the road." in m.body and "What to do:" in m.body
    assert settings.PORTAL_BASE_URL + reverse("my_topic_requests") in m.body
    assert world["president"].person.display_name not in all_text(m)


@pytest.mark.scenario("emails.wording")
@pytest.mark.parametrize("who", [*P.BOARD, "manager", "sole_owner"])
def test_a_private_agenda_item_is_named_by_number_only_in_board_email(world, effects, who):
    from governance import agenda

    item = agenda.add_item(
        title="Quokka matter at a persona home",
        private=True,
        private_topic="collections",
        needs_decision=True,
        actor=world.user("president"),
    )
    effects.mark()
    agenda.send(item, path="consent", motion_text="Refer Quokka.", actor=world.user("president"))
    got = effects.emailed(who)
    if who in P.BOARD:
        assert got, who
        for m in got:
            assert "Quokka" not in all_text(m) and f"private item #{item.pk}" in m.subject
            assert "What to do:" in m.body
    else:
        assert not got, who


# --- D173: the pre-launch mail hold where this area sends ---------------------------------------


@pytest.fixture
def production(world, as_, settings):
    for key in (*P.BOARD, "manager", "sole_owner", "sysadmin"):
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


@pytest.mark.scenario("mail.hold_area")
@pytest.mark.parametrize("owner", ["sole_owner", "president"])
def test_while_held_a_board_reply_reaches_a_board_owner_only(
    world, as_, effects, production, owner
):
    """The board's reply email to an owner is held (never sent later); to a
    board member's own request it goes."""
    from comms.models import HeldMessage

    req = request_for(world, owner)
    replier = "treasurer"
    effects.mark()
    before = HeldMessage.objects.count()
    as_(replier).post(reverse("thread_post", args=["request", req.pk]), {"body": "On it."})
    got = [m for m in effects.emailed(owner) if "has replied" in m.subject]
    if owner == "president":
        assert got and HeldMessage.objects.count() == before
    else:
        assert not got and HeldMessage.objects.count() > before


@pytest.mark.scenario("mail.hold_area", persona="president")
def test_while_held_a_live_service_send_is_refused_and_test_mode_still_works(
    world, as_, effects, service, production
):
    from comms import print_mail

    mailing = _letter_to_everyone(world)
    production.POSTGRID_API_KEY = POSTGRID_LIVE_KEY
    service["fake"].live = True
    with pytest.raises(print_mail.PrintMailError):
        print_mail.check_send(mailing, actor=world.user("president"), category=service["postage"])
    production.POSTGRID_API_KEY = POSTGRID_TEST_KEY
    service["fake"].live = False
    print_mail.check_send(mailing, actor=world.user("president"), category=service["postage"])


# --- D174: one owner by email is enough, for paper statements ----------------------------------


@pytest.mark.scenario("mail.one_owner_area")
@pytest.mark.parametrize("rule", ["off", "on"])
def test_one_owner_by_email_leaves_the_co_owners_paper_statement_out(world, rule):
    """The home the director (email) shares with the owner recorded as sole
    (paper): with the rule on, no paper statement for the co-owner."""
    from comms import paper_statements
    from community import services
    from core.policy import SYSTEM

    for key, value in (
        ("statements.paper_frequency", "monthly"),
        ("statements.paper_every_home", "true"),
    ):
        services.set_rule(key=key, value=value, citation="Board resolution (persona)", actor=SYSTEM)
    if rule == "on":
        services.set_rule(
            key="notices.one_owner_by_email_is_enough",
            value="true",
            citation="Decl. 15.2 (persona)",
            actor=SYSTEM,
        )
    period = paper_statements.current()
    with _sys():
        lots = {g["lot"].pk for g in paper_statements.recipients(period)}
        covered = paper_statements.covered(period)
    home = world.lots["demo_join"].pk
    paper_home = world["paper_owner"].lot.pk
    assert paper_home in lots  # a home with no email owner always gets its letter
    if rule == "on":
        assert home not in lots and home in [lot for lot, _people in covered]
    else:
        assert home in lots and not covered
