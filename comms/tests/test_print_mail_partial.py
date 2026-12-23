"""One unreadable address no longer holds up a whole mailing (owner
2026-12-04: "if one is wrong, it shouldn't hold up the rest of the batch"):
the print-and-mail service takes every letter it can read; the others are
listed with why and printed from the mailing's page. Only paper statements
may go in part; a notice every owner must get (a meeting, vote or budget
notice, a collection letter, certified mail) still goes to all or none, so
its "mailed" record stays true (review F1). An unreadable return address
stops everything. Fake PostGrid; fictional data only."""

from __future__ import annotations

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from comms import papermail, print_mail
from comms.models import ProviderPiece
from comms.tests.test_print_mail import w  # noqa: F401  (fixture)
from comms.tests.worker import run_sends
from community.models import CommunityProfile
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access
from core.tests.pdftext import pdf_text

pytestmark = pytest.mark.django_db
STREET = "100 Makebelieve Creek Drive"  # one street line and no town line: unreadable


def _everyone(w):  # noqa: F811
    """A paper statement batch to every home, one of them unreadable."""
    from django.utils import timezone

    from comms import paper_statements
    from community import services as community

    lot = LotFactory(street_address=STREET)
    make_member(lots=[lot], email="owner-u@example.test")
    mailing = paper_statements.prepare_opening(
        community.paper_mail_groups(everyone=True),
        opening_on=timezone.localdate(),
        actor=w["board"],
    )
    return lot, mailing


def test_a_notice_every_owner_must_get_is_not_sent_in_part(w):  # noqa: F811
    lot = LotFactory(street_address=STREET)
    make_member(lots=[lot], email="owner-n@example.test")
    mailing = papermail.create_mailing(
        actor=w["board"],
        defaults=papermail.source_defaults(),
        subject="A letter to every owner (test)",
        body="Dear {owner_names},\n\nTest.",
    )
    plan = print_mail.plan(mailing)
    assert plan.skipped and not plan.partial_ok
    with pytest.raises(print_mail.PrintMailError, match="all of them together"):
        print_mail.send(mailing, actor=w["board"], category=w["postage"])
    assert not print_mail.provider_mailing(mailing) and not w["fake"].letters()


def test_the_homes_page_does_not_call_a_skipped_statement_mailed(w, client):  # noqa: F811
    lot, mailing = _everyone(w)
    print_mail.send(mailing, actor=w["board"], category=w["postage"])
    client.force_login(w["board"])
    page = client.get(reverse("lot_ledger", args=[lot.pk])).content.decode()
    assert 'data-testid="paper-statement-skipped"' in page
    other = client.get(reverse("lot_ledger", args=[w["lot_a"].pk])).content.decode()
    assert 'data-testid="paper-statement-skipped"' not in other


def test_the_audit_names_the_letters_not_sent_by_index_only(w):  # noqa: F811
    _lot, mailing = _everyone(w)
    result = print_mail.send(mailing, actor=w["board"], category=w["postage"])
    ev = AuditEvent.objects.get(action="mailing.service_sent")
    assert ev.metadata["skipped"] == ",".join(str(x["index"]) for x in result.skipped)
    assert "Makebelieve" not in str(ev.metadata)


def test_the_readable_letters_go_and_the_other_is_listed(w):  # noqa: F811
    lot, mailing = _everyone(w)
    plan = print_mail.plan(mailing)
    assert plan.problems == [] and len(plan.skipped) == 1 and plan.sendable == plan.letters - 1
    assert lot.label in plan.skipped[0]["reason"]
    result = print_mail.send(mailing, actor=w["board"], category=w["postage"])
    with system_access("t"):
        lots = set(
            ProviderPiece.objects.filter(provider_mailing=result.provider_mailing).values_list(
                "lot_id", flat=True
            )
        )
    assert lot.pk not in lots and {w["lot_a"].pk, w["lot_b"].pk} <= lots
    assert [x["lot"] for x in result.skipped] == [lot]
    assert result.provider_mailing.pieces_count == result.pieces == len(lots)


def test_the_page_lists_and_prints_the_letters_not_sent(w, client):  # noqa: F811
    lot, mailing = _everyone(w)
    client.force_login(w["board"])
    page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert 'data-testid="print-mail-skipped-plan"' in page and "Send through PostGrid" in page
    client.post(reverse("paper_mail_send", args=[mailing.pk]), {"category": w["postage"].pk})
    run_sends(mailing)
    body = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert "could not go through the service" in body
    assert 'data-testid="print-mail-skipped"' in body and lot.label in body
    pdf = client.get(reverse("paper_mail_letters", args=[mailing.pk]) + "?skipped=1")
    assert pdf.status_code == 200 and pdf["Content-Type"] == "application/pdf"
    text = pdf_text(b"".join(pdf.streaming_content) if pdf.streaming else pdf.content)
    assert "Makebelieve" in text and "Alpha Way" not in text and "Beta Way" not in text
    ev = AuditEvent.objects.filter(action="mailing.printed").order_by("-id").first()
    assert ev is not None and ev.metadata.get("format") == "letters_skipped"


def test_nothing_readable_is_refused_with_the_reason(w):  # noqa: F811
    lot = LotFactory(street_address=STREET)
    make_member(lots=[lot], email="owner-v@example.test")
    mailing = papermail.create_mailing(
        actor=w["board"],
        defaults=papermail.source_defaults(),
        subject="One home (test)",
        body="Test.",
        lot_id=lot.pk,
    )
    with pytest.raises(print_mail.PrintMailError, match=lot.label):
        print_mail.send(mailing, actor=w["board"], category=w["postage"])
    assert not print_mail.provider_mailing(mailing)


def test_an_unreadable_return_address_still_stops_everything(w):  # noqa: F811
    CommunityProfile.objects.filter(pk=1).update(letterhead="Example HOA", remit_to="")
    _lot, mailing = _everyone(w)
    with pytest.raises(print_mail.PrintMailError, match="return address"):
        print_mail.send(mailing, actor=w["board"], category=w["postage"])
    assert not print_mail.provider_mailing(mailing) and not w["fake"].letters()


def test_owners_cannot_print_the_letters_not_sent(w, client):  # noqa: F811
    _lot, mailing = _everyone(w)
    print_mail.send(mailing, actor=w["board"], category=w["postage"])
    client.force_login(w["owner_a"])
    reply = client.get(reverse("paper_mail_letters", args=[mailing.pk]) + "?skipped=1")
    assert reply.status_code in (403, 404)


def test_a_statement_batch_sends_the_letter_and_the_statement(w):  # noqa: F811
    """Owner 2026-12-04: through PostGrid only the covering letter arrived;
    each home's piece is the letter, then that home's statement (PostGrid's
    since D-ONE-SHEET: the statement alone, ``test_own_first_page.py``)."""
    from comms.paper_statements import BODY

    _lot, mailing = _everyone(w)
    letter = next(x for x in papermail.letters(mailing) if x["lot"].street_address != STREET)
    data, pages = papermail.one_letter_pdf(mailing, letter)
    text = pdf_text(data)
    assert BODY.split(".")[0] in text  # the covering letter
    assert "Account activity" in text  # the statement itself
    assert pages >= 2
