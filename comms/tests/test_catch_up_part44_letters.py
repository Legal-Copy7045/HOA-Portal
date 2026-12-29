"""Catch-up part 44, paper mail (#689) and the wording of letters and emails (#690)."""

import datetime
from unittest import mock

import pytest
from django.core import mail
from django.core.mail import EmailMessage
from django.urls import reverse
from django.utils import timezone

from arc import signoffs
from arc.models import SignoffRequest
from arc.tests.test_review_fixes_088 import _neighbors_state
from arc.tests.test_signoffs import w as nw  # noqa: F401
from comms import combine, document_send, papermail, print_mail
from comms.models import Mailing, ProviderPiece, ProviderPieceEvent
from comms.tests.test_combine import _letter as _letter_for
from comms.tests.test_combine import _pair
from comms.tests.test_combine import w as cw  # noqa: F401
from comms.tests.test_cr_sweep_part8 import books_w, notice  # noqa: F401
from comms.tests.test_document_send import service  # noqa: F401
from comms.tests.test_document_send import w as dsw  # noqa: F401
from comms.tests.test_print_mail import _case_copy, _live, _rule
from comms.tests.test_print_mail import w as pw  # noqa: F401
from community import services as community
from community.models import CommunityProfile, ContactProfile, Ownership, Person
from community.tests.factories import LotFactory, days_ago, make_member
from community.tests.test_delivery_no_login import _owner
from core import email_html, pdf
from core.my_items import items_for
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from core.text import ended

pytestmark = pytest.mark.django_db


@pytest.fixture
def w(dsw):  # noqa: F811
    """What ``service`` asks for."""
    return dsw


# --- Letters the service canceled ------------------------------------------------------------


def _titles(user) -> dict[str, str]:
    return {i.title: i.detail for i in items_for(user)}


def test_a_letter_canceled_after_it_was_taken_is_on_my_items(pw, settings):  # noqa: F811
    _live(pw, settings)
    _rule(pw)
    _case, _letter, m = _case_copy(pw)
    row = print_mail.send(m, actor=pw["board"], category=pw["postage"]).provider_mailing
    before = set(_titles(pw["board"]))
    for order in pw["fake"].orders.values():
        pw["fake"].status[order["id"]] = {"status": "cancelled"}
    print_mail.poll()
    new = {t: d for t, d in _titles(pw["board"]).items() if t not in before}
    (title,) = {t for t in new if "was not sent by PostGrid" in t}
    assert "still on the owner's account" in new[title]
    rows = print_mail.piece_rows(row)
    assert all(r["failed"] and r["words"] == "Not sent: PostGrid canceled it" for r in rows)
    assert document_send.mailings_state([m]) != "sent"  # so it can be sent again (SIR-501)
    for r in rows:
        print_mail.mark_checked(r["piece"], actor=pw["board"])
    assert title not in _titles(pw["board"])


def test_a_canceled_letters_cost_taken_back_is_not_mentioned(pw, settings):  # noqa: F811
    from ledger import collection_costs
    from ledger import services as ledger

    _live(pw, settings)
    _rule(pw)
    _case, letter, m = _case_copy(pw)
    print_mail.send(m, actor=pw["board"], category=pw["postage"])
    cost = collection_costs.existing(letter)
    assert collection_costs.charged_for([m.pk]) == {m.pk: cost.amount_cents}
    ledger.reverse_entry(cost.entry, reason="Canceled by PostGrid", actor=pw["board"])
    assert collection_costs.charged_for([m.pk]) == {}


# --- Never twice by accident -----------------------------------------------------------------


def test_a_letter_canceled_before_this_release_is_pointed_out_too(pw, settings):  # noqa: F811
    _live(pw, settings)
    _rule(pw)
    _case, _letter, m = _case_copy(pw)
    row = print_mail.send(m, actor=pw["board"], category=pw["postage"]).provider_mailing
    with system_access("t"):
        for piece in ProviderPiece.objects.filter(
            provider_mailing=row
        ):  # as 0.196.0 kept it: the status alone, never read again
            print_mail._record(piece, ProviderPieceEvent.STATUS, "cancelled")
    print_mail.poll()
    print_mail.poll()
    assert [t for t in _titles(pw["board"]) if "was not sent by PostGrid" in t]
    assert print_mail.all_canceled(m)


def test_a_letter_canceled_in_a_combined_mailing_can_be_sent_again(cw, settings):  # noqa: F811
    _live(cw, settings)
    one, two = _pair(cw)
    alone = _letter_for(cw, "For one home", lot=cw["lot_a"])
    combined = combine.create([one, two, alone], actor=cw["board"])
    print_mail.send(combined, actor=cw["board"], category=cw["postage"])
    assert document_send.mailings_state([one]) == "sent"
    with system_access("t"):
        pieces = {
            p.lot_id: p.order_id
            for p in ProviderPiece.objects.filter(provider_mailing__mailing=combined)
        }
    cw["fake"].status[pieces[cw["lot_a"].pk]] = {"status": "cancelled"}
    print_mail.poll()  # one home's envelope: only the letter to that home alone went to nobody
    assert document_send.mailings_state([alone]) == ""
    assert document_send.mailings_state([one]) == "sent"
    cw["fake"].status[pieces[cw["lot_b"].pk]] = {"status": "cancelled"}
    print_mail.poll()
    assert document_send.mailings_state([one, two]) == ""


def test_a_second_press_of_send_by_mail_is_asked_first(dsw, service, client):  # noqa: F811
    client.force_login(dsw["board"])
    form = {"channel": "mail", "mail_class": "first_class", "next": dsw["page"]}
    assert 'name="again"' not in client.get(dsw["page"]).content.decode()
    client.post(dsw["url"], form)
    page = client.post(dsw["url"], form, follow=True).content.decode()
    assert "was already sent or prepared" in page and 'name="again"' in page
    with system_access("t"):
        assert Mailing.objects.count() == 1
    client.post(dsw["url"], form | {"again": "1"})
    with system_access("t"):
        assert Mailing.objects.count() == 2


def test_a_second_paper_copy_of_a_case_letter_is_asked_first(pw, settings, client):  # noqa: F811
    _live(pw, settings)
    case, letter, m = _case_copy(pw)
    print_mail.send(m, actor=pw["board"], category=pw["postage"])
    client.force_login(pw["board"])
    page = client.get(reverse("collection_detail", args=[case.pk])).content.decode()
    assert "paper copy mailed" in page and "was already mailed. Prepare another" in page
    url = reverse("collection_paper_copy", args=[case.pk])
    page = client.post(url, {"letter": letter.pk}, follow=True).content.decode()
    assert "already prepared or mailed" in page
    with system_access("t"):
        assert Mailing.objects.count() == 1
    client.post(url, {"letter": letter.pk, "again": "1"})
    with system_access("t"):
        assert Mailing.objects.count() == 2


@pytest.mark.parametrize("answered", [False, True], ids=["waiting", "answered"])
def test_an_owner_of_both_neighbor_homes_is_asked_for_both(nw, answered):  # noqa: F811
    with system_access("t"):
        pat = Person.objects.get(display_name="Pat Paper")
    second = LotFactory()
    community.record_ownership(person=pat, lot=second, start_date=days_ago(300), actor=SYSTEM)
    signoffs.set_neighbors(
        nw["applicant_lot"], left=second, right=nw["paper_lot"], actor=nw["board"]
    )
    req = _neighbors_state(nw)
    result = document_send.send("arc_signoff_form", str(req.pk), channel="mail", actor=nw["board"])
    with system_access("t"):
        m = Mailing.objects.get(pk=result["mailing_id"])
        first = m.groups[0]["lot"]
        if answered:  # the home the letter is prepared for, before it is marked mailed
            SignoffRequest.objects.filter(arc_request=req, lot_id=first).update(state="approved")
    papermail.record_mailed(m, actor=nw["board"], mailed_on=timezone.localdate())
    with system_access("t"):
        asked = dict(
            SignoffRequest.objects.filter(arc_request=req, lot__isnull=False).values_list(
                "lot_id", "sent_at"
            )
        )
    homes = {nw["paper_lot"].pk, second.pk} - ({first} if answered else set())
    assert all(asked[pk] for pk in homes)


def test_co_owners_with_one_address_get_one_notice():
    from comms.tests.test_bounces import send_meeting_notice
    from governance import services as gov

    lot = LotFactory(street_address="12 Shared Lane")
    with system_access("t"):
        for name in ("Pat Reed", "Sam Reed"):
            p = Person.objects.create(display_name=name, email="reeds@example.com")
            Ownership.objects.create(person=p, lot=lot, start_date=datetime.date(2020, 1, 1))
            ContactProfile.objects.create(person=p, electronic_notice_consent=True)
    board = make_member(board=True, email="nb@example.com")
    meeting = gov.create_meeting(
        title="Annual meeting",
        kind="annual",
        location="Town hall",
        starts_at=timezone.now() + datetime.timedelta(days=30),
        actor=board,
    )
    from governance import agenda

    agenda.add_item(title="Treasurer's report", meeting=meeting, actor=board)
    mail.outbox.clear()
    send_meeting_notice(meeting, actor=board)
    assert sum(m.to == ["reeds@example.com"] for m in mail.outbox) == 1


def test_an_address_changed_during_a_stop_never_costs_the_next_owner_the_notice(notice):  # noqa: F811
    """The first owner was written to at an old address, then took up the second one's."""
    from comms import owner_comms

    rows = [
        {"person_id": pk, "emails": ["shared@example.com"], "lot_ids": [], "reason": ""}
        for pk in (1, 2)
    ]
    mail.outbox.clear()
    with (
        mock.patch.object(owner_comms, "email_people", return_value=[1, 2]),
        mock.patch.object(owner_comms, "is_prelaunch", return_value=False),
        mock.patch("community.services.owner_notice_plan", return_value=rows),
        mock.patch.object(owner_comms, "paper_instead"),
    ):
        assert owner_comms.deliver_emails(notice["comm"], skip=1) == 2
        assert [m.to for m in mail.outbox] == [["shared@example.com"]]
        mail.outbox.clear()
        assert owner_comms.deliver_emails(notice["comm"]) == 2
    assert len(mail.outbox) == 1  # one run writes to a shared address once


@pytest.mark.parametrize("newer_first", [False, True], ids=["higher", "lower"])
def test_a_home_added_after_the_letters_were_made_is_not_asked_by_them(nw, newer_first):  # noqa: F811
    with system_access("t"):
        pat = Person.objects.get(display_name="Pat Paper")
    req = _neighbors_state(nw)
    result = document_send.send("arc_signoff_form", str(req.pk), channel="mail", actor=nw["board"])
    second = LotFactory()
    community.record_ownership(person=pat, lot=second, start_date=days_ago(300), actor=SYSTEM)
    with system_access("t"):
        added = SignoffRequest.objects.create(arc_request=req, lot=second, created_by=nw["board"])
        m = Mailing.objects.get(pk=result["mailing_id"])
        old = SignoffRequest.objects.get(arc_request=req, lot=nw["paper_lot"])
        if newer_first:  # the added home becomes the one a letter to Pat would name
            SignoffRequest.objects.filter(pk=old.pk).update(state="approved")
    papermail.record_mailed(m, actor=nw["board"], mailed_on=timezone.localdate())
    with system_access("t"):
        added.refresh_from_db()
        old.refresh_from_db()
    assert added.sent_at is None
    assert newer_first or old.sent_at is not None


def test_a_home_put_back_after_the_letters_were_made_is_not_asked_by_them(nw):  # noqa: F811
    with system_access("t"):
        pat = Person.objects.get(display_name="Pat Paper")
    second = LotFactory()
    community.record_ownership(person=pat, lot=second, start_date=days_ago(300), actor=SYSTEM)
    req = _neighbors_state(nw)
    signoff = signoffs.add_signoff_lot(req, second, actor=nw["board"])
    signoffs.withdraw_signoff(signoff, actor=nw["board"])
    result = document_send.send("arc_signoff_form", str(req.pk), channel="mail", actor=nw["board"])
    signoffs.add_signoff_lot(req, second, actor=nw["board"])
    with system_access("t"):
        m = Mailing.objects.get(pk=result["mailing_id"])
    papermail.record_mailed(m, actor=nw["board"], mailed_on=timezone.localdate())
    with system_access("t"):
        signoff.refresh_from_db()
    assert signoff.state == "pending" and signoff.sent_at is None


# --- The words on letters --------------------------------------------------------------------


def _letter_pdf(pw, *names, body="Body text.") -> bytes:  # noqa: F811
    lot = LotFactory(street_address="7 Lakeview Lane\nAnytown, PA 19380")
    for name in names:
        _owner(lot, name)
    m = papermail.create_mailing(
        actor=pw["board"],
        defaults=papermail.source_defaults(),
        subject="Subject",
        body=body,
        everyone=True,
        lot_id=lot.pk,
    )
    (letter,) = papermail.letters(m)
    return papermail.one_letter_pdf(m, letter)[0]


def _letter(pw, *names, **kw) -> str:  # noqa: F811
    return pdf_text(_letter_pdf(pw, *names, **kw))


def test_a_name_the_letter_cannot_print_is_the_owner(pw):  # noqa: F811
    text = _letter(pw, "山田 太郎", "Sam Madeup")
    assert "??" not in text and "? ?" not in text
    assert "The Owner and Sam Madeup" in text and "Dear Owner and Sam Madeup:" in text


def test_names_that_print_are_left_alone():
    for name in ("Łukasz Nguyễn O\u2019Brien-Señor", "Who? & Co"):
        assert pdf.readable_name(name) == name


def test_a_long_dear_line_is_wrapped(pw):  # noqa: F811
    long = "Alexandria-Wilhelmina Montgomery-Featherstonehaugh, Trustee of the Lakeview Trust"
    data = _letter_pdf(pw, long, "Sam Madeup")
    assert "Sam Madeup:" in pdf_text(data)
    line = next(x for x in data.decode("latin-1").splitlines() if "(Dear " in x)
    assert "Sam Madeup:" not in line


def test_a_mistyped_placeholder_is_refused_with_its_name(pw):  # noqa: F811
    with pytest.raises(papermail.PaperMailError, match=r"\{meeting_date\} is not a placeholder"):
        _letter(pw, "Sam Madeup", body="Dear {owner_names}, on {meeting_date}.")


def test_a_letter_says_the_board_when_no_contact_is_set():
    profile = CommunityProfile.get()
    profile.letter_contact = profile.signin_help_contact = ""
    assert pdf.letter_contact(profile) == "the board"
    profile.signin_help_contact = "help@example.com"
    assert pdf.letter_contact(profile) == "help@example.com"


def test_the_violation_notice_greets_everyone_and_needs_no_login():
    from compliance import services as compliance
    from compliance.models import Violation

    lot = LotFactory(street_address="8 Lakeview Lane\nAnytown, PA 19380")
    _owner(lot, "Casey Madeup")
    _owner(lot, "Morgan Madeup")
    v = Violation(
        lot=lot,
        category="other",
        description="A boat in the yard.",
        observed_on=timezone.localdate(),
        noticed_at=timezone.now(),
    )
    text = " ".join(pdf_text(compliance.notice_letter(v)).split())
    assert "Dear Casey Madeup & Morgan Madeup," in text
    assert "with or without an account, by writing to" in text


def test_the_welcome_letter_reads_well_without_an_amount():
    from community import welcome_letter

    assert "due on the {due_on} of each month" in welcome_letter.DEFAULT_BODY
    assert [welcome_letter._ordinal(n) for n in (1, 2, 3, 11, 22, 28)] == [
        "1st",
        "2nd",
        "3rd",
        "11th",
        "22nd",
        "28th",
    ]


def test_the_email_request_letter_never_says_to_sign_in_for_email():
    from accounts.services import email_request_letters_pdf

    lot = LotFactory(street_address="9 Lakeview Lane\nAnytown, PA 19380")
    make_member(lots=[lot])  # a co-owner with an account
    casey = _owner(lot, "Casey Madeup")
    boxes = []
    real = pdf.prefer_email_block

    def spy(*a, **k):
        boxes.append(real(*a, **k))
        return boxes[-1]

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(pdf, "prefer_email_block", spy)
        email_request_letters_pdf([{"person": casey, "lot": lot}])
    assert [b.audience for b in boxes] == [pdf.PE_NO_ACCOUNT]


# --- The words on emails ---------------------------------------------------------------------


def _html(to="owner@example.com", body="Hello there.", **kw) -> str:
    message = EmailMessage("[X] The board has replied", body, None, [to], **kw)
    email_html.add_html(message)
    return message.alternatives[0][0]


def test_an_email_that_takes_replies_never_says_not_to_reply():
    assert "Please do not reply" in _html()
    assert "Please do not reply" not in _html(reply_to=["board+abc@example.com"])
    assert "Please do not reply" not in _html(body="You can reply to this email to ask.")


def test_the_footer_names_my_profile_only_to_someone_with_an_account():
    member = make_member(email="pat@example.com")
    assert "My profile" in _html(member.email)
    outside = _html("vendor@example.com")
    assert "My profile" not in outside and "has this email address on record" in outside


def test_the_stop_link_reads_as_words():
    html = _html(
        body="To stop emails from this conversation, reply STOP or use this link: "
        "mailto:board+abcdefghjkmn@example.com?subject=STOP"
    )
    assert ">mailto:" not in html and "send STOP by email</a>" in html
    assert 'href="mailto:board+abcdefghjkmn@example.com?subject=STOP"' in html


def test_an_address_a_person_typed_stays_as_typed():
    html = _html(body="Write to mailto:office@example.com?subject=Card today.")
    assert "send STOP" not in html and "mailto:office@example.com" in html


def test_a_title_with_a_question_mark_gets_no_period():
    assert ended("Plant more trees?") == "Plant more trees?"
    assert ended("Budget 2027") == "Budget 2027."
