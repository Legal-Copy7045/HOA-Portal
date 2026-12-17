"""An emailed copy of each collection notice to the owners who accepted
email notice (D153, owner 2026-11-30)."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Account, ContactKind, ContactProfile, Ownership, Person
from community.tests.factories import LotFactory, PersonFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import accounting as acc
from ledger import collection_policy as cp
from ledger import services
from ledger.models import CollectionCase, CollectionLetter, EntryKind

pytestmark = pytest.mark.django_db
CITE = "Collection policy, Board resolution 2027-02 (demo)"


def ago(days):
    return timezone.localdate() - datetime.timedelta(days=days)


def consent(user, yes=True):
    with system_access("t"):
        person = Person.objects.get(user=user)
        ContactProfile.objects.update_or_create(
            person=person, defaults={"electronic_notice_consent": yes}
        )


@pytest.fixture
def w():
    board = make_member(board=True)
    board2 = make_member(board=True)
    lot = LotFactory(street_address="1 Alpha Way")
    yes = make_member(lots=[lot], email="yes-owner@example.test")
    # An owner on paper with no email on file: paper only (owner 2026-12-17).
    no = PersonFactory(email="")
    community.record_ownership(person=no, lot=lot, start_date=ago(400), actor=SYSTEM)
    with system_access("t"):
        ContactProfile.objects.create(person=no, electronic_notice_consent=False)
    consent(yes)
    with system_access("t"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    for kind, email in (
        (ContactKind.TENANT, "tenant@example.test"),
        (ContactKind.VIEW_ONLY, "viewonly@example.test"),
        (ContactKind.AUTHORIZED, "authorized@example.test"),
    ):
        person = PersonFactory(email=email)
        with system_access("t"):
            ContactProfile.objects.create(person=person, electronic_notice_consent=True)
        community.add_account_contact(account, person=person, kind=kind, actor=SYSTEM)
    services.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=15000,
        description="Assessment share (test)",
        posted_on=ago(40),
        actor=SYSTEM,  # free-form charges: the system or a charge-back (D146)
    )
    return {
        "board": board,
        "board2": board2,
        "manager": make_member(roles=["manager"]),
        "lot": lot,
        "yes": yes,
        "no": no,
    }


def _letter(w, django_capture_on_commit_callbacks):
    case = services.open_case(lot=w["lot"], actor=w["manager"])
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        acc.generate_case_letter(case, actor=w["manager"])
    return case


def test_consenting_owner_gets_a_copy_with_the_pdf(w, django_capture_on_commit_callbacks):
    case = _letter(w, django_capture_on_commit_callbacks)
    assert [m.to for m in mail.outbox] == [["yes-owner@example.test"]]
    message = mail.outbox[0]
    assert "official notice" in message.body and "$150.00" in message.body
    assert str(w["lot"].number) not in message.subject and "Alpha" not in message.subject
    name, data, kind = message.attachments[0]
    assert kind == "application/pdf" and data.startswith(b"%PDF") and name == "first-notice.pdf"
    with system_access("t"):
        assert CollectionLetter.objects.get(case=case).emailed_to == 1


def test_former_owner_never_gets_it(w, django_capture_on_commit_callbacks):
    with system_access("t"):
        ownership = Ownership.objects.active().get(person__user=w["yes"], lot=w["lot"])
    community.end_ownership(ownership, actor=SYSTEM)
    case = _letter(w, django_capture_on_commit_callbacks)
    assert not mail.outbox
    with system_access("t"):
        assert CollectionLetter.objects.get(case=case).emailed_to == 0


def test_extra_notice_address_is_included(w, django_capture_on_commit_callbacks):
    with system_access("t"):
        person = Person.objects.get(user=w["yes"])
    community.add_contact_method(
        person, kind="email", value="yes-extra@example.test", notices=True, actor=SYSTEM
    )
    _letter(w, django_capture_on_commit_callbacks)
    assert sorted(m.to[0] for m in mail.outbox) == [
        "yes-extra@example.test",
        "yes-owner@example.test",
    ]


def test_audit_has_the_count_and_no_address(w, django_capture_on_commit_callbacks):
    _letter(w, django_capture_on_commit_callbacks)
    ev = AuditEvent.objects.filter(action="ledger.notice_generated").latest("id")
    assert ev.metadata["emailed"] == 1
    assert "example.test" not in str(ev.metadata)


def test_case_page_letter_says_how_many_were_emailed(w, client):
    case = services.open_case(lot=w["lot"], actor=w["manager"])
    client.force_login(w["manager"])
    r = client.post(reverse("collection_letter", args=[case.pk]))
    assert r["Content-Type"] == "application/pdf"
    page = client.get(reverse("collection_detail", args=[case.pk])).content.decode()
    assert "Emailed to 1 owner address" in page
    assert "emailed to 1 address" in page


def test_no_owner_email_on_file_means_paper_only(w, client, django_capture_on_commit_callbacks):
    lot = LotFactory(street_address="2 Alpha Way")
    owner = PersonFactory(email="")
    community.record_ownership(person=owner, lot=lot, start_date=ago(400), actor=SYSTEM)
    services.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=15000,
        description="Assessment share (test)",
        posted_on=ago(40),
        actor=SYSTEM,
    )
    case = services.open_case(lot=lot, actor=w["manager"])
    client.force_login(w["manager"])
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        client.post(reverse("collection_letter", args=[case.pk]))
    assert not mail.outbox
    page = client.get(reverse("collection_detail", args=[case.pk])).content.decode()
    assert "the paper copy is the only one" in page and "paper only" in page


def _policy(board):
    for key, value in {"first_notice": 30, "second_notice": 60, "final_notice": 90}.items():
        community.set_rule(
            key=f"collections.{key}_days", value=str(value), citation=CITE, actor=board
        )


def test_one_click_step_sends_the_copy_too(w, client, django_capture_on_commit_callbacks):
    _policy(w["board"])
    client.force_login(w["board"])
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(reverse("collection_step", args=[w["lot"].pk]), {"step": "first"})
    assert r.status_code in (200, 302)
    assert [m.to for m in mail.outbox] == [["yes-owner@example.test"]]
    case = CollectionCase.objects.unscoped("t").get(lot=w["lot"])
    assert CollectionLetter.objects.unscoped("t").get(case=case).emailed_to == 1


def test_own_home_still_refused_and_nothing_sent(w, django_capture_on_commit_callbacks):
    _policy(w["board"])
    with system_access("t"):
        member_person = Person.objects.get(user=w["yes"])
    community.record_board_seat(
        person=member_person, seat_type="owner_elected", term_start=ago(10), actor=SYSTEM
    )
    mail.outbox.clear()
    with pytest.raises(cp.CollectionPolicyError):
        cp.take_step(w["lot"], cp.FIRST, actor=w["yes"])
    assert not mail.outbox


def test_owner_cannot_generate_a_notice(w, client):
    case = services.open_case(lot=w["lot"], actor=w["manager"])
    client.force_login(w["yes"])
    r = client.post(reverse("collection_letter", args=[case.pk]))
    assert r.status_code in (403, 404)
    assert not CollectionLetter.objects.unscoped("t").exists()


def test_case_page_history_and_letters_are_laid_out_to_read(w, client):
    """Owner 2026-12-01: on the collection case page the history rows and
    the letters list are scoped for a roomy layout (title full width, the
    date and actor below; each letter's title, meta line and buttons
    stacked), without changing the dashboard's grid timeline."""
    import re
    from pathlib import Path

    case = services.open_case(lot=w["lot"], actor=w["manager"])
    client.force_login(w["manager"])
    client.post(reverse("collection_letter", args=[case.pk]))
    page = client.get(reverse("collection_detail", args=[case.pk])).content.decode()
    assert re.search(r'class="case-history"[^>]*>\s*(?:<section[^>]*>\s*)?', page)
    history = page.split('class="case-history"', 1)[1]
    assert '<ol class="timeline">' in history and 'class="when"' in history
    letters = page.split('class="list case-letters"', 1)[1].split("</ul>", 1)[0]
    assert (
        'class="case-letter-title"' in letters and 'class="small muted case-letter-meta"' in letters
    )
    css = (Path(__file__).resolve().parents[2] / "static/css/site.css").read_text()
    assert ".case-history .timeline li { display: block; }" in css
    assert ".case-letters > li { flex-wrap: wrap;" in css
    assert ".case-letters > li > form.inline { flex: 1 1 100%; }" in css


def test_every_owner_email_on_file_also_gets_the_collection_copy(
    w, django_capture_on_commit_callbacks
):
    """Owner 2026-12-17: collection letters "can go by email as well (hit
    from all angles)", and a login is the owner's choice: an owner on paper
    with a login gets it at their sign-in email, one without a login at the
    email on file; one with no email gets paper only."""
    paper = make_member(lots=[w["lot"]], email="paper-login@example.test")
    consent(paper, yes=False)
    nologin = PersonFactory(email="paper-nologin@example.test")
    community.record_ownership(person=nologin, lot=w["lot"], start_date=ago(400), actor=SYSTEM)
    case = _letter(w, django_capture_on_commit_callbacks)
    sent = sorted(a for m in mail.outbox for a in m.to)
    assert sent == [
        "paper-login@example.test",
        "paper-nologin@example.test",
        "yes-owner@example.test",
    ]
    with system_access("t"):
        assert CollectionLetter.objects.get(case=case).emailed_to == 3


def test_the_collection_copy_never_says_the_owner_chose_email(
    w, django_capture_on_commit_callbacks
):
    """0.128.0 review BUG-004: the copy now goes to every owner email on
    file, so it says why without claiming a choice the owner never made."""
    nologin = PersonFactory(email="nologin-words@example.test")
    community.record_ownership(person=nologin, lot=w["lot"], start_date=ago(400), actor=SYSTEM)
    _letter(w, django_capture_on_commit_callbacks)
    body = next(m.body for m in mail.outbox if "nologin-words@example.test" in m.to)
    assert "chose to receive official notices by email" not in body
    assert "your email address is on file for this home" in body
