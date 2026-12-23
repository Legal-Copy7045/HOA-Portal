"""Combined mailings (owner 2026-12-12, D-COMBINE): several prepared Paper
mail mailings in one envelope per home, so the postage is paid once. A fake
PostGrid replaces the transport: nothing reaches the network. Synthetic data
only."""

from __future__ import annotations

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import combine, papermail, postgrid, print_mail
from comms.models import CombinedPart, MailingEvent, MailingKind, ProviderPiece
from comms.tests.test_print_mail import LIVE_KEY, FakePostGrid, _case_copy
from community.models import CommunityProfile, Role
from community.tests.factories import LotFactory, make_member
from core import features
from core.append_only import AppendOnlyError
from core.my_items import items_for
from core.policy import SYSTEM
from core.tests.pdftext import pdf_text
from operations import services as ops

pytestmark = pytest.mark.django_db
TEST_KEY = "test_sk_" + "Q1w2E3r4T5y6U7i8"  # fictional


@pytest.fixture
def w(settings, monkeypatch):
    settings.POSTGRID_API_KEY = TEST_KEY
    fake = FakePostGrid()
    monkeypatch.setattr(postgrid, "transport", fake)
    features.set_feature("print_mail_service", True, actor=SYSTEM)
    profile = CommunityProfile.get()
    profile.legal_name = "Example Farms HOA"
    profile.letterhead = "Example Farms HOA\n9 Office Park\nAnytown, PA 19380\ninfo@example.com"
    profile.save()
    board = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    lot_a = LotFactory(street_address="1 Alpha Way\nAnytown, PA 19380")
    lot_b = LotFactory(street_address="2 Beta Way\nAnytown, PA 19380")
    owner_a = make_member(lots=[lot_a], email="owner-a@example.test")
    owner_b = make_member(lots=[lot_b], email="owner-b@example.test")
    postage = ops.save_category(code="5350", name="Postage and printing", actor=board)
    return {
        "fake": fake,
        "board": board,
        "manager": manager,
        "lot_a": lot_a,
        "lot_b": lot_b,
        "owner_a": owner_a,
        "owner_b": owner_b,
        "postage": postage,
    }


def _letter(w, subject, *, lot=None, certified=False):
    return papermail.create_mailing(
        actor=w["board"],
        defaults=papermail.source_defaults(),
        subject=subject,
        body=f"{subject}: the details are on the portal.",
        everyone=True,
        lot_id=lot.pk if lot else None,
        certified=certified,
    )


def _pair(w):
    return _letter(w, "Pool opening"), _letter(w, "Snow removal")


def _event(mailing):
    return MailingEvent.objects.unscoped("t").filter(mailing=mailing).first()


# --- Planning -----------------------------------------------------------------------------


def test_two_mailings_to_the_same_homes_make_one_envelope_each(w):
    one, two = _pair(w)
    combo = combine.plan([one, two])
    assert combo.letters_alone == 4 and len(combo.envelopes) == 2
    assert {e.lot.pk for e in combo.envelopes} == {w["lot_a"].pk, w["lot_b"].pk}
    assert all([i.mailing for i in e.items] == [one, two] for e in combo.envelopes)
    # Postage once per home: the saving is one letter's base price per home,
    # less a blank back page between the documents when printed double-sided.
    assert combo.priced and combo.saved_cents > 0
    assert combo.cents_alone - combo.cents_combined == combo.saved_cents


def test_a_letter_for_one_home_only_shares_that_home_s_envelope(w):
    everyone = _letter(w, "Annual meeting")
    only_a = _letter(w, "Your fence", lot=w["lot_a"])
    combo = combine.plan([only_a, everyone])
    by_lot = {e.lot.pk: e for e in combo.envelopes}
    assert len(combo.envelopes) == 2 and len(combo.shared) == 1
    assert [i.mailing for i in by_lot[w["lot_a"].pk].items] == [everyone, only_a]
    assert [i.mailing for i in by_lot[w["lot_b"].pk].items] == [everyone]


def test_too_many_sheets_start_a_second_envelope(w, monkeypatch):
    one, two = _pair(w)
    monkeypatch.setattr(combine, "MAX_SHEETS", 1)  # no address sheet (D-ONE-SHEET)
    combo = combine.plan([one, two], double_sided=False)
    assert len(combo.envelopes) == 4 and not combo.shared
    with pytest.raises(combine.CombineError, match="saves nothing"):
        combine.create([one, two], actor=w["board"], double_sided=False)


def test_certified_letters_and_collection_notices_go_alone(w):
    plain = _letter(w, "Pool opening")
    certified = _letter(w, "Final notice", certified=True)
    _case, _l, case_copy = _case_copy(w)
    notice = papermail.create_mailing(
        actor=w["board"],
        defaults=papermail.source_defaults(template="first"),
        subject="Past-due assessments",
        body="Your account is past due.",
        lot_id=w["lot_b"].pk,
        everyone=True,
    )
    combo = combine.plan([plain, certified, case_copy, notice])
    reasons = {m.pk: why for m, why in combo.refused}
    assert "certified" in reasons[certified.pk]
    assert "collection notice" in reasons[case_copy.pk]
    assert "delinquency notice" in reasons[notice.pk]
    assert combo.mailings == [plain]
    with pytest.raises(combine.CombineError):
        combine.create([plain, certified], actor=w["board"])


def test_marked_or_sent_mailings_cannot_be_combined(w):
    one, two = _pair(w)
    papermail.record_mailed(one, actor=w["board"], mailed_on=timezone.localdate())
    assert "already marked" in combine.why_not(one)
    with pytest.raises(combine.CombineError):
        combine.create([one, two], actor=w["board"])


def test_only_the_board_and_manager_combine(w):
    one, two = _pair(w)
    with pytest.raises(PermissionDenied):
        combine.create([one, two], actor=w["owner_a"])
    combined = combine.create([one, two], actor=w["manager"])
    assert combined.kind == MailingKind.COMBINED


# --- Preparing --------------------------------------------------------------------------


def test_prepared_once_append_only_and_audited_with_counts(w):
    one, two = _pair(w)
    combined = combine.create([two, one], actor=w["board"])
    assert combined.letters_count == 2 and combined.homes_count == 2
    assert combine.part_ids(combined) == [one.pk, two.pk]
    rows = list(CombinedPart.objects.unscoped("t").filter(combined=combined))
    assert [r.part_id for r in rows] == [one.pk, two.pk]
    with pytest.raises(AppendOnlyError):
        rows[0].delete()
    ev = AuditEvent.objects.get(action="mailing.combined")
    assert ev.metadata["envelopes"] == 2 and ev.metadata["letters_alone"] == 4
    assert "owner" not in str(ev.metadata) and "Alpha" not in str(ev.metadata)
    # A part goes only with its combined mailing.
    assert combine.holder(one) == combined
    assert "already in the combined mailing" in combine.why_not(one)
    with pytest.raises(papermail.PaperMailError, match="combined mailing"):
        papermail.record_mailed(one, actor=w["board"], mailed_on=timezone.localdate())
    with pytest.raises(print_mail.PrintMailError, match="combined mailing"):
        print_mail.check_send(one, actor=w["board"], category=w["postage"])
    with pytest.raises(combine.CombineError):
        combine.create([one, _letter(w, "Another")], actor=w["board"])
    with pytest.raises(combine.CombineError):
        combine.create([combined, _letter(w, "Yet another")], actor=w["board"])


def test_the_envelope_carries_each_document_in_order(w):
    one, two = _pair(w)
    combined = combine.create([one, two], actor=w["board"], double_sided=True)
    letter = papermail.letters(combined)[0]
    made = print_mail.service_letter(combined, letter)
    data, pages = made.pdf, made.pages
    assert made.own_page  # the addresses go on the first document
    text = pdf_text(data)
    assert text.index("Pool opening") < text.index("Snow removal")
    assert pages == 3  # the first letter, its blank back, the second letter
    # The send page's estimate counts each envelope's pages, kept when prepared.
    assert {p.pages for p in print_mail.plan(combined).pieces} == {3}
    printed, total = papermail.letters_pdf(combined, duplex=True)
    assert total == 8  # two envelopes of three pages, each padded to a front side
    assert "Snow removal" in pdf_text(printed)


# --- Sending and closing -------------------------------------------------------------------


def test_test_mode_send_posts_one_piece_per_home_and_closes_the_parts(w):
    one, two = _pair(w)
    combined = combine.create([one, two], actor=w["board"])
    result = print_mail.send(combined, actor=w["board"], category=w["postage"])
    assert result.pieces == 2 and len(w["fake"].letters()) == 2
    pieces = ProviderPiece.objects.unscoped("t").filter(provider_mailing=result.provider_mailing)
    assert sorted(p.lot_id for p in pieces) == sorted([w["lot_a"].pk, w["lot_b"].pk])
    assert _event(combined).kind == "discarded"
    for part in (one, two):
        event = _event(part)
        assert event.kind == "discarded" and event.combined_id == combined.pk
        assert combine.holder(part) == combined  # closed together: still linked


def test_live_send_marks_every_part_mailed_with_the_link(w, settings, client):
    settings.POSTGRID_API_KEY = LIVE_KEY
    w["fake"].live = True
    one, two = _pair(w)
    combined = combine.create([one, two], actor=w["board"])
    result = print_mail.send(combined, actor=w["board"], category=w["postage"])
    assert result.live and result.invoice is not None
    assert result.invoice.amount_cents == result.estimated_cents
    for part in (one, two):
        event = _event(part)
        assert event.kind == "mailed" and event.mailed_on == timezone.localdate()
        assert event.combined_id == combined.pk
    assert AuditEvent.objects.filter(action="mailing.mailed").count() == 3
    client.force_login(w["board"])
    page = client.get(reverse("paper_mail")).content.decode()
    assert page.count('data-testid="combined-link"') == 2
    detail = client.get(reverse("paper_mail_detail", args=[one.pk])).content.decode()
    assert (
        'data-testid="carried-by"' in detail
        and reverse("paper_mail_detail", args=[combined.pk]) in detail
    )


def test_marked_mailed_by_hand_marks_the_parts_the_same_day(w):
    one, two = _pair(w)
    combined = combine.create([one, two], actor=w["board"])
    day = timezone.localdate()
    papermail.record_mailed(combined, actor=w["board"], mailed_on=day)
    assert _event(one).mailed_on == day and _event(two).mailed_on == day


def test_not_sending_the_combined_mailing_lets_the_parts_go_again(w):
    one, two = _pair(w)
    combined = combine.create([one, two], actor=w["board"])
    papermail.record_mailed(combined, actor=w["board"], discard=True)
    assert _event(one) is None and combine.holder(one) is None
    assert AuditEvent.objects.filter(action="mailing.combined_released").exists()
    again = combine.create([one, two], actor=w["board"])
    assert combine.holder(one) == again
    papermail.record_mailed(again, actor=w["board"], discard=True)
    print_mail.send(one, actor=w["board"], category=w["postage"])  # alone, as before
    assert _event(one).combined_id is None


def test_my_items_lists_the_combined_mailing_not_its_parts(w):
    one, two = _pair(w)
    combined = combine.create([one, two], actor=w["board"])
    open_ids = {m.pk for m in papermail.open_mailings()}
    assert combined.pk in open_ids and not open_ids & {one.pk, two.pk}
    titles = [i.title for i in items_for(w["board"]) if i.area == "Paper mail"]
    assert any(combined.subject in t for t in titles)


def test_partial_send_only_when_every_part_allows_it(w):
    one, two = _pair(w)
    combined = combine.create([one, two], actor=w["board"])
    assert not print_mail.partial_ok(combined)  # letters go to all or none


# --- Pages ------------------------------------------------------------------------------


def test_board_ticks_previews_and_prepares(w, client):
    one, two = _pair(w)
    client.force_login(w["board"])
    page = client.get(reverse("paper_mail")).content.decode()
    assert page.count('data-testid="combine-tick"') == 2
    preview = client.get(reverse("paper_mail_combine"), {"m": [one.pk, two.pk]})
    body = preview.content.decode()
    assert preview.status_code == 200 and 'data-testid="combine-create"' in body
    assert body.count('data-testid="combine-envelope"') == 2
    done = client.post(reverse("paper_mail_combine"), {"m": [one.pk, two.pk]})
    combined = combine.holder(one)
    assert done.status_code == 302 and done.url == reverse("paper_mail_detail", args=[combined.pk])
    detail = client.get(done.url).content.decode()
    assert 'data-testid="combined-parts"' in detail and "Snow removal" in detail
    listing = client.get(reverse("paper_mail")).content.decode()
    assert 'data-testid="combine-tick"' not in listing  # nothing open left to combine
    assert listing.count('data-testid="in-combined"') == 2


def test_one_ticked_mailing_goes_back_with_a_message(w, client):
    one, _two = _pair(w)
    client.force_login(w["manager"])
    response = client.get(reverse("paper_mail_combine"), {"m": [one.pk]})
    assert response.status_code == 302


@pytest.mark.parametrize("method", ["get", "post"])
def test_owners_cannot_reach_the_combine_page(w, client, method):
    one, two = _pair(w)
    client.force_login(w["owner_a"])
    response = getattr(client, method)(reverse("paper_mail_combine"), {"m": [one.pk, two.pk]})
    assert response.status_code in (403, 404)
    assert not CombinedPart.objects.unscoped("t").exists()


def test_an_envelope_that_starts_with_a_form_of_its_own_counts_the_address_page(w, monkeypatch):
    """D-ONE-SHEET: PostGrid adds its page only when the first document leaves
    no place for the addresses; the sheets and the price count it."""
    from comms import print_mail

    monkeypatch.setattr(print_mail, "provider", lambda: print_mail.POSTGRID)
    mailings = _pair(w)

    def planned(own_page):
        made = print_mail.ServiceLetter(b"", 2, own_page)
        monkeypatch.setattr(print_mail, "service_letter", lambda *a, **k: made)
        return combine.plan(mailings, double_sided=False)

    one, two = planned(True), planned(False)
    assert not any(e.address_page for e in one.envelopes)
    assert all(e.address_page for e in two.envelopes)
    assert one.shared and two.shared and two.cents_combined > one.cents_combined
    monkeypatch.setattr(combine, "MAX_SHEETS", 4)  # 2 + 2 pages, or five sheets with its page
    assert planned(True).shared and not planned(False).shared
