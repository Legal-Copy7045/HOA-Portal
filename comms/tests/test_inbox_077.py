"""The Inbox, 0.77.0 (owner 2026-12-05, Monday list items 2, 3 and 5):

- File under type-ahead: the list's "File the selected…" and the email page's
  "Add to an item" show matching items as one types (``inbox_find_items``, a
  piece of the page), with the same scoped lookup as the plain Find, which
  keeps working without a script.
- The phishing check: "Possible phishing" with plain reasons on the list and
  the email; a warning only (never deletes, blocks or files); no personal
  data in logs.
- The Public Suffix List (``comms.domains``) in the sender check and the
  phishing check.

Fictional data only."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from django.urls import reverse

from comms import domains, inbox_parse, inbox_phishing, inbox_reader
from comms.models import InboundEmail, InboxAuth, InboxPhishingCheck, InboxTopicKind
from comms.tests import test_inbox_filing_073 as filing
from comms.tests import test_inbox_receiving as rx
from comms.tests import test_inbox_ui as ui
from comms.tests.fake_imap import FakeMailbox
from community.tests.factories import make_member
from core.append_only import AppendOnlyError
from core.scoping import system_access

pytestmark = pytest.mark.django_db

inbox_on = filing.inbox_on
w = filing.w
mail = filing.mail
text_mail = ui.mail  # with text, auth detail and the "Other email" hold
setup = rx.setup

FIND = reverse("inbox_find_items")


def _find(client, user, query: str):
    client.force_login(user)
    return client.get(FIND + query)


# --- File under type-ahead ------------------------------------------------------------------


def test_bulk_type_ahead_shows_matching_items_with_the_file_button(client, w):
    response = _find(client, w["board"], "?for=bulk&q=Alpha")
    assert response.status_code == 200
    html = response.content.decode()
    assert f'data-testid="pick-request-{w["req_a"].pk}"' in html
    assert f'data-testid="pick-request-{w["req_b"].pk}"' not in html
    # The radios and the button belong to the list's form.
    assert 'form="inbox-bulk"' in html and 'data-testid="bulk-file"' in html
    assert "<html" not in html  # a piece of the page only


def test_bulk_type_ahead_by_person_name_and_none_found(client, w):
    html = _find(client, w["manager"], f"?for=bulk&q={w['person_a'].display_name}").content
    assert f"pick-request-{w['req_a'].pk}".encode() in html
    html = _find(client, w["board"], "?for=bulk&q=nothing-like-this").content.decode()
    assert 'data-testid="bulk-none"' in html
    # One letter: nothing is looked up.
    html = _find(client, w["board"], "?for=bulk&q=A").content.decode()
    assert "pick-" not in html


def test_bulk_type_ahead_limits_the_search_text(client, w, monkeypatch):
    seen = []
    real = filing.inbox_filing.search

    def spy(q, actor, **kw):
        seen.append(q)
        return real(q, actor, **kw)

    monkeypatch.setattr(filing.inbox_filing, "search", spy)
    response = _find(client, w["board"], "?for=bulk&q=" + "Alpha " * 200)
    assert response.status_code == 200
    assert seen and len(seen[0]) <= filing.inbox_filing.SEARCH_MAX


@pytest.mark.parametrize("who", ["owner_a", "owner_b", "auditor", "arc"])
def test_bulk_type_ahead_is_refused_to_owners_auditors_and_reviewers(client, w, who):
    response = _find(client, w[who], "?for=bulk&q=Alpha")
    assert response.status_code in (403, 404)
    assert b"pick-request" not in response.content


def test_email_type_ahead_finds_other_items_through_scoping(client, w):
    email = mail(sender="pat@owners.example", people=[w["person_a"]])
    response = _find(client, w["board"], f"?for=email&email={email.pk}&q=Bravo")
    assert response.status_code == 200
    html = response.content.decode()
    assert f'data-testid="pick-request-{w["req_b"].pk}"' in html
    # The sender's own items are already on the page: not repeated.
    assert f'data-testid="pick-request-{w["req_a"].pk}"' not in html
    assert reverse("inbox_add", args=[email.pk]) in html
    assert 'name="csrfmiddlewaretoken"' in html


def test_email_type_ahead_none_found_says_so(client, w):
    email = mail()
    html = _find(client, w["board"], f"?for=email&email={email.pk}&q=zzzz-none").content.decode()
    assert 'data-testid="item-search-none"' in html


@pytest.mark.parametrize("who", ["owner_a", "owner_b"])
def test_email_type_ahead_is_refused_to_owners(client, w, who):
    email = mail(sender="pat@owners.example", people=[w["person_a"]])
    response = _find(client, w[who], f"?for=email&email={email.pk}&q=Alpha")
    assert response.status_code in (403, 404)
    assert b"pick-request" not in response.content


def test_email_type_ahead_auditor_reads_but_never_acts(client, w):
    email = mail()
    response = _find(client, w["auditor"], f"?for=email&email={email.pk}&q=Alpha")
    assert response.status_code == 403


def test_email_type_ahead_out_of_scope_email_is_404(client, w):
    from comms.models import InboxTopicAddress

    # An ARC reviewer sees the ARC topic's email only: another email is 404.
    InboxTopicAddress.objects.create(
        local_part="arc", kind=InboxTopicKind.ARC, arc_reviewers_see=True
    )
    email = mail()
    assert _find(client, w["arc"], f"?for=email&email={email.pk}&q=Alpha").status_code == 404
    for bad in ("0", "x", "99999999"):
        assert _find(client, w["board"], f"?for=email&email={bad}&q=Alpha").status_code == 404


def test_type_ahead_is_404_with_the_feature_off(client, w):
    from core import features
    from core.policy import SYSTEM

    features.set_feature("inbox", False, actor=SYSTEM)
    assert _find(client, w["board"], "?for=bulk&q=Alpha").status_code == 404


def test_pages_carry_the_type_ahead_and_keep_the_plain_search(client, w):
    a = mail(subject="First")
    client.force_login(w["board"])
    html = client.get(reverse("inbox") + "?view=unsorted").content.decode()
    assert "data-item-find" in html and f"{FIND}?for=bulk" in html
    assert 'data-testid="bulk-find"' in html  # the plain Find items button stays
    # Without a script: Find items shows the same results in place.
    html = client.post(
        reverse("inbox_bulk"),
        {"step": "find", "emails": [str(a.pk)], "find": "Alpha", "view": "unsorted"},
    ).content.decode()
    found = html[html.index('data-testid="bulk-found"') :]
    assert f'data-testid="pick-request-{w["req_a"].pk}"' in found
    email = mail(sender="pat@owners.example", people=[w["person_a"]])
    html = client.get(reverse("inbox_email", args=[email.pk])).content.decode()
    assert f"{FIND}?for=email&amp;email={email.pk}" in html
    html = client.get(reverse("inbox_email", args=[email.pk]) + "?find=Bravo").content.decode()
    found = html[html.index('data-testid="add-found"') :]
    assert f'data-testid="pick-request-{w["req_b"].pk}"' in found


def test_the_file_under_address_still_redirects_a_get(client, w):
    # The 0.74.0 fix stays: a GET with a tab goes to the Inbox, never 405.
    client.force_login(w["board"])
    response = client.get(reverse("inbox_bulk") + "?view=held")
    assert response.status_code == 302 and response["Location"].startswith(reverse("inbox"))


def test_the_script_runs_no_markup_of_its_own():
    script = Path("static/js/item-find.js").read_text()
    assert "innerHTML" not in script and "eval(" not in script
    assert "DOMParser" in script and 'credentials: "same-origin"' in script
    assert "item-find.js" in Path("templates/base.html").read_text()


# --- Registrable domains ----------------------------------------------------------------------


def test_registrable_domains_come_from_the_public_suffix_list():
    assert domains.registrable("mail.example.co.uk") == "example.co.uk"
    assert domains.registrable("co.uk") == ""
    assert domains.label("mail.oakcreekfarms.org") == "oakcreekfarms"
    assert domains.is_public_suffix("com") and not domains.is_public_suffix("example.com")
    # Hostile input is "no domain", never an error.
    for bad in ("", "a" * 300, "x..y", "-bad-.com", "sp ace.com", "\u202e.com"):
        assert domains.registrable(bad) == ""


# --- The phishing check: look-alike domains --------------------------------------------------


@pytest.mark.parametrize(
    "sender",
    [
        "0akcreekfarms.org",  # zero for o
        "oakcreekfarrns.org",  # rn for m
        "oakcreekframs.org",  # two letters swapped
        "oakcreekfarm.org",  # one letter missing
        "oakcreekfarms.com",  # the same name under another ending
        "oakcreekfarms-billing.org",  # words added
        "secure-oakcreekfarms.net",
        "oakcreekfarms.org.pay.example",  # the real domain at the front
        "xn--akcreekfarms-3fk.org",  # a Cyrillic letter for o (shown as its letters)
    ],
)
def test_look_alike_domains_are_found(sender):
    assert inbox_phishing.looks_like(f"mail.{sender}", "oakcreekfarms.org")


@pytest.mark.parametrize(
    "sender",
    ["oakcreekfarms.org", "mail.oakcreekfarms.org", "maplewood.example", "gmail.com", "oak.org"],
)
def test_the_real_domain_and_unrelated_ones_are_not_look_alikes(sender):
    assert not inbox_phishing.looks_like(sender, "oakcreekfarms.org")


def facts(**kw) -> inbox_phishing.Known:
    base = {
        "own": {"oakcreekfarms.org"},
        "contacts": {"owners.example", "gmail.com"},
        "board": [("jane treasurer", {"jane@owners.example"})],
        "association": ["oak creek farms homeowners association", "oak creek farms"],
    }
    base.update(kw)
    return inbox_phishing.Known(**base)


def run(**kw):
    args = {
        "sender_address": "someone@else.example",
        "sender_name": "",
        "subject": "Hello",
        "text": "Is the pool open?",
        "auth": "checked",
        "auth_detail": "spf=pass dkim=pass dmarc=pass",
        "links": (),
        "facts": facts(),
    }
    args.update(kw)
    return inbox_phishing.check(**args)


def test_an_ordinary_checked_email_has_no_reasons():
    assert run().codes == []
    assert run(sender_address="pat@owners.example", sender_name="Pat Owner").codes == []


def test_look_alike_sender_domains_are_reasons_in_plain_words():
    result = run(sender_address="billing@oakcreekfarrns.org")
    assert result.codes == [inbox_phishing.LOOKALIKE]
    assert "looks like oakcreekfarms.org" in result.reasons[0]
    assert "association's own domain" in result.reasons[0]
    result = run(sender_address="x@gmai1.com")
    assert "a domain known for one of the association's contacts" in result.reasons[0]
    # A known contact's own domain is never a look-alike.
    assert run(sender_address="sam@owners.example").codes == []


def test_a_board_members_name_from_an_outside_address():
    result = run(sender_address="jane.t@freemail.example", sender_name="Jane Treasurer")
    assert inbox_phishing.NAME_BOARD in result.codes
    assert "board member's name" in result.reasons[0]
    # From one of her own addresses: no reason.
    assert run(sender_address="jane@owners.example", sender_name="Jane Treasurer").codes == []
    # A different person who shares a first name only: no reason.
    assert run(sender_address="x@else.example", sender_name="Jane Doe").codes == []


@pytest.mark.parametrize("name", ["Oak Creek Farms HOA", "The Board", "HOA Treasurer"])
def test_the_associations_name_from_an_outside_address(name):
    result = run(sender_address="office@freemail.example", sender_name=name)
    assert inbox_phishing.NAME_ASSOCIATION in result.codes
    # From the association's own domain, checked: no reason.
    assert run(sender_address="board@oakcreekfarms.org", sender_name=name).codes == []


def test_the_associations_own_domain_not_confirmed():
    result = run(
        sender_address="board@oakcreekfarms.org", auth="not_checked", auth_detail="no result"
    )
    assert inbox_phishing.OWN_DOMAIN_UNCONFIRMED in result.codes


def test_links_whose_words_name_another_site():
    result = run(
        links=[
            ("www.oakcreekfarms.org/pay", "https://pay.attacker.example/login"),
            ("Click here", "https://somewhere.example/"),  # words name no site: fine
            ("https://bank.example", "https://www.bank.example/x"),  # same site
            ("Pay", "mailto:x@y.example"),
        ]
    )
    assert result.codes == [inbox_phishing.LINK_MISMATCH]
    assert "shows oakcreekfarms.org but goes to attacker.example" in result.reasons[0]
    result = run(links=[("Statement", "http://192.0.2.7/statement")])
    assert result.codes == [inbox_phishing.LINK_NUMBERS]


def test_payment_and_bank_change_wording():
    result = run(text="Our bank details have changed; send the payment to the new account.")
    assert inbox_phishing.PAYMENT in result.codes
    result = run(subject="Gift cards needed", text="Can you buy gift cards for the party?")
    assert inbox_phishing.PAYMENT in result.codes


def test_urgent_wording_counts_only_with_another_reason():
    assert run(subject="URGENT: water leak", text="Please come immediately.").codes == []
    result = run(subject="Urgent", text="Wire transfer the dues immediately.")
    assert result.codes == [inbox_phishing.PAYMENT, inbox_phishing.URGENT]


def test_failed_or_missing_sender_check():
    result = run(auth="not_checked", auth_detail="spf=fail dkim=none dmarc=fail")
    assert result.codes == [inbox_phishing.AUTH_FAILED]
    result = run(auth="not_checked", auth_detail="no result")
    assert result.codes == [inbox_phishing.AUTH_MISSING]
    assert "could not confirm who sent it" in result.reasons[0]


def test_hostile_input_is_bounded():
    result = run(
        sender_address="x@" + "a" * 300 + ".example",
        sender_name="Jane Treasurer" * 50,
        subject="s" * 10_000,
        text="wire transfer " * 50_000,
        links=[("www.a.example", "https://b.example/")] * 1000,
    )
    assert len(result.codes) <= inbox_phishing.MAX_REASONS
    assert all(len(r) <= inbox_phishing.MAX_REASON_CHARS for r in result.reasons)


# --- Reading mail: the check is kept, never stops the read ------------------------------------

PHISH_HTML = (
    "<p>Our bank details have changed. Pay immediately at "
    '<a href="https://pay.attacker.example/x">www.oakcreek.example/pay</a>.</p>'
)


def _html_mail(**kw) -> bytes:
    return rx.raw_email(content_type="text/html; charset=utf-8", body=PHISH_HTML, **kw)


def test_the_reader_keeps_the_check_with_link_reasons(setup, caplog):
    box = FakeMailbox()
    box.deliver(_html_mail(sender="treasurer@oakcreek-billing.example", to=rx.REPLY))
    with caplog.at_level(logging.INFO):
        result = inbox_reader.poll(factory=box.factory())
    assert result["imported"] == 1
    with system_access("t"):
        email = InboundEmail.objects.get()
        row = InboxPhishingCheck.objects.get(email=email)
    assert row.links_read
    codes = row.codes.split(",")
    assert inbox_phishing.LINK_MISMATCH in codes and inbox_phishing.PAYMENT in codes
    assert inbox_phishing.URGENT in codes
    # A warning only: the email waits in the Inbox as any other.
    assert email.state == "inbox"
    # No address, domain, name or subject in the logs.
    logged = " ".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
    assert "oakcreek-billing" not in logged and "attacker.example" not in logged
    # The kept row is append-only.
    with pytest.raises(AppendOnlyError), system_access("t"):
        InboxPhishingCheck.objects.filter(pk=row.pk).update(codes="")


def test_one_failing_check_never_stops_the_read(setup, monkeypatch):
    def broken(**kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(inbox_phishing, "check", broken)
    box = FakeMailbox()
    box.deliver(_html_mail(message_id="<p1@x>"))
    box.deliver(rx.raw_email(message_id="<p2@x>"))
    result = inbox_reader.poll(factory=box.factory())
    assert result["imported"] == 2 and result["failed"] == 0
    with system_access("t"):
        assert not InboxPhishingCheck.objects.exists()


def test_parse_reads_links_with_limits():
    raw = rx.raw_email(
        content_type="text/html; charset=utf-8",
        body="".join(f'<a href="https://x{i}.example/">site{i}.example</a>' for i in range(300)),
    )
    parsed = inbox_parse.parse(raw)
    assert len(parsed.links) == inbox_parse.MAX_LINKS
    assert parsed.links[0] == ("site0.example", "https://x0.example/")


# --- The pages --------------------------------------------------------------------------------


def test_list_and_email_page_show_possible_phishing_with_reasons(client, w):
    email = text_mail(
        sender="office@freemail.example",
        subject="Dues",
        text="Our bank details have changed, send the payment to the new account.",
    )
    client.force_login(w["board"])
    html = client.get(reverse("inbox") + "?view=unsorted").content.decode()
    row = html[html.index(f'data-testid="phishing-{email.pk}"') :][:600]
    assert "Possible phishing" in row and "payments or bank details" in row
    html = client.get(reverse("inbox_email", args=[email.pk])).content.decode()
    box = html[html.index('data-testid="phishing"') :][:1500]
    assert "Possible phishing" in box and "payments or bank details" in box
    assert "warning only: nothing was deleted or blocked" in box
    # Checked once, kept: an email read before 0.77.0 gets its row the first time.
    with system_access("t"):
        assert InboxPhishingCheck.objects.filter(email=email).count() == 1


def test_an_ordinary_email_shows_no_warning(client, w):
    email = text_mail(sender="pat@owners.example", people=[w["person_a"]], text="Thanks!")
    client.force_login(w["board"])
    html = client.get(reverse("inbox_email", args=[email.pk])).content.decode()
    assert 'data-testid="phishing"' not in html


@pytest.mark.parametrize("who", ["owner_a", "owner_b"])
def test_owners_never_see_the_email_or_its_check(client, w, who):
    email = text_mail(text="Wire transfer the dues now.")
    client.force_login(w[who])
    assert client.get(reverse("inbox_email", args=[email.pk])).status_code in (403, 404)
    with system_access("t"):
        inbox_phishing.warnings_for([email])
    assert not InboxPhishingCheck.objects.for_user(w[who]).exists()


def test_auditor_reads_the_warning(client, w):
    email = text_mail(text="Please wire transfer the money today.")
    client.force_login(w["auditor"])
    html = client.get(reverse("inbox_email", args=[email.pk])).content.decode()
    assert 'data-testid="phishing"' in html


def test_board_names_from_the_database(w):
    from community.models import Person

    seat_holder = make_member(board=True)
    with system_access("t"):
        Person.objects.filter(user=seat_holder).update(display_name="Robin Fictional")
    found = inbox_phishing.known()
    names = [n for n, _ in found.board]
    assert "robin fictional" in names
    addresses = dict(found.board)["robin fictional"]
    assert seat_holder.email.lower() in addresses


def test_not_checked_email_reason_on_the_page(client, w):
    email = text_mail(auth=InboxAuth.NOT_CHECKED, auth_detail="spf=fail dmarc=fail")
    client.force_login(w["board"])
    html = client.get(reverse("inbox_email", args=[email.pk])).content.decode()
    assert "sender check failed" in html
