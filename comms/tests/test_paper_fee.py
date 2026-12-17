"""The board's paper mail fee on optional documents (D-PAPERFEE, owner
2026-12-17): off by default; only optional documents (paper statements,
announcements marked optional); charged when a letter is recorded mailed to
owners who have not chosen email (chose paper, never answered, no login),
never to those who chose email, never on official notices; obvious to owners
before they choose; every letter that carries it prints the "get these by
email" box with the fee."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import paper_fee, paper_statements, papermail
from comms.models import Mailing, MailingKind, PaperMailFee
from community import services as community
from community.models import ContactProfile, Person, Role
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from ledger import services as ledger
from ledger.models import LedgerEntry

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()
RESOLUTION = "Board resolution 2027-02"


def _profile(person, **fields):
    with system_access("test"):
        profile, _ = ContactProfile.objects.get_or_create(person=person)
        for k, v in fields.items():
            setattr(profile, k, v)
        profile.save()
    return profile


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


def _rule(key, value, citation="Board policy 1"):
    community.set_rule(key=key, value=value, citation=citation, actor=SYSTEM)


def _fee(cents="200", starts=None, documents=None):
    _rule(paper_fee.FEE_RULE, cents, RESOLUTION)
    _rule(paper_fee.FROM_RULE, (starts or days_ago(10)).isoformat(), RESOLUTION)
    if documents is not None:
        _rule(paper_fee.DOCS_RULE, documents, RESOLUTION)


@pytest.fixture
def w():
    board = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    lots = [LotFactory(street_address=f"{n} Example Lane\nAnytown, PA 19380") for n in (1, 2, 3, 4)]
    # 1: an owner with no login who never answered -> paper, pays.
    nologin = PersonFactory(display_name="Nora Nologin")
    community.record_ownership(person=nologin, lot=lots[0], start_date=days_ago(100), actor=SYSTEM)
    # 2: chose email and signs in -> no paper at all.
    emailed = make_member(lots=[lots[1]])
    _profile(_person(emailed), electronic_notice_consent=True, consent_changed_at=timezone.now())
    # 3: signs in and chose paper -> paper, pays.
    post = make_member(lots=[lots[2]])
    _profile(_person(post), electronic_notice_consent=False, consent_changed_at=timezone.now())
    # 4: chose email but has no login -> a paper statement, never the fee.
    chose_email = PersonFactory(display_name="Ed Email")
    community.record_ownership(
        person=chose_email, lot=lots[3], start_date=days_ago(100), actor=SYSTEM
    )
    _profile(chose_email, electronic_notice_consent=True, consent_changed_at=timezone.now())
    for lot in lots:
        ledger.post_charge(
            lot=lot,
            kind="other_charge",
            amount_cents=2500,
            description="Gate fob",
            posted_on=TODAY,
            actor=SYSTEM,
        )
    _rule("statements.paper_frequency", "monthly")
    return {"board": board, "manager": manager, "lots": lots, "post": post, "emailed": emailed}


def _fees(lot):
    with system_access("t"):
        return list(LedgerEntry.objects.filter(lot=lot, description__startswith="Paper mail fee"))


# --- Off by default and the board's resolution -------------------------------------------


def test_no_fee_until_the_board_sets_amount_day_and_resolution(w):
    assert paper_fee.current() is None
    mailing = paper_statements.prepare(actor=w["board"])
    papermail.record_mailed(mailing, actor=w["manager"], mailed_on=TODAY)
    assert not PaperMailFee.objects.unscoped("t").exists()
    # The amount alone is not enough: the first day is needed too.
    _rule(paper_fee.FEE_RULE, "200", RESOLUTION)
    assert paper_fee.current() is None
    _rule(paper_fee.FROM_RULE, TODAY.isoformat(), RESOLUTION)
    fee = paper_fee.current()
    assert fee.cents == 200 and fee.citation == RESOLUTION
    assert fee.documents == {paper_fee.STATEMENTS, paper_fee.NEWSLETTERS}


def test_the_fee_and_its_day_need_the_board_resolution():
    with pytest.raises(community.CommunityError):
        community.set_rule(key=paper_fee.FEE_RULE, value="200", citation="", actor=SYSTEM)
    with pytest.raises(community.CommunityError):
        community.set_rule(
            key=paper_fee.FROM_RULE, value=TODAY.isoformat(), citation="", actor=SYSTEM
        )


def test_a_typo_sized_fee_is_refused():
    with pytest.raises(community.CommunityError):
        _rule(paper_fee.FEE_RULE, "250000", RESOLUTION)


def test_an_owner_cannot_set_the_fee(w):
    from django.core.exceptions import PermissionDenied

    with pytest.raises((PermissionDenied, community.CommunityError)):
        community.set_rule(
            key=paper_fee.FEE_RULE, value="200", citation=RESOLUTION, actor=w["post"]
        )


# --- Official notices never carry it -----------------------------------------------------


def test_every_mailing_kind_is_classified_and_official_ones_never_charge():
    for kind in MailingKind.values:
        doc = paper_fee.document_of(Mailing(kind=kind))
        assert doc == "" or doc in paper_fee.BY_KEY, kind
    officials = [d.key for d in paper_fee.DOCUMENTS if d.official]
    assert {"meeting", "budget", "special_assessment", "voting", "invitation", "resale"} <= set(
        officials
    )
    for key in paper_fee.UNCLEAR:
        assert paper_fee.BY_KEY[key].official  # unclear defaults to official
    fee = paper_fee.Fee(
        cents=200, starts=TODAY, citation=RESOLUTION, documents=frozenset(paper_fee.BY_KEY)
    )
    for key in officials:
        assert not fee.applies_to(key)
    assert fee.applies_to(paper_fee.STATEMENTS) and fee.applies_to(paper_fee.NEWSLETTERS)


def test_the_documents_rule_offers_only_optional_documents():
    from community.rules import REGISTRY

    keys = {k for k, _label in REGISTRY[paper_fee.DOCS_RULE].choices}
    assert keys == {d.key for d in paper_fee.DOCUMENTS if not d.official}
    with pytest.raises(community.CommunityError):
        _rule(paper_fee.DOCS_RULE, "meeting", RESOLUTION)


def test_a_meeting_notice_mailing_is_never_charged(w):
    _fee(documents="statements,newsletters")
    meeting = Mailing(kind=MailingKind.MEETING, groups=[{"lot": w["lots"][0].pk, "people": [1]}])
    assert paper_fee.letter_words(meeting, meeting.groups[0]) == ()
    assert not paper_fee.optional_for(meeting)
    assert paper_fee.on_mailed(meeting, TODAY) == 0


# --- Charging on statements --------------------------------------------------------------


def test_marking_paper_statements_mailed_charges_the_homes_that_have_not_chosen_email(w):
    _fee()
    mailing = paper_statements.prepare(actor=w["board"])
    papermail.record_mailed(mailing, actor=w["manager"], mailed_on=TODAY)
    lots = w["lots"]
    assert len(_fees(lots[0])) == 1  # never answered, no login
    assert len(_fees(lots[2])) == 1  # chose paper
    assert _fees(lots[1]) == []  # chose email: no paper at all
    assert _fees(lots[3]) == []  # chose email, no login: paper statement, no fee
    entry = _fees(lots[0])[0]
    assert entry.amount_cents == 200 and entry.kind == "other_charge"
    assert RESOLUTION in entry.description and entry.posted_by_id is None
    rows = PaperMailFee.objects.unscoped("t").filter(mailing=mailing)
    assert rows.count() == 2 and {r.document for r in rows} == {paper_fee.STATEMENTS}
    assert AuditEvent.objects.filter(action="mailing.paper_fee_charged").count() == 2
    assert paper_fee.charged_for(mailing)["cents"] == 400


def test_a_board_member_marking_their_own_homes_statement_still_charges_by_rule(w):
    _fee()
    board_home = LotFactory(street_address="9 Example Lane\nAnytown, PA 19380")
    with system_access("t"):
        me = Person.objects.get(user=w["board"])
    community.record_ownership(person=me, lot=board_home, start_date=days_ago(50), actor=SYSTEM)
    _profile(me, electronic_notice_consent=False, consent_changed_at=timezone.now())
    ledger.post_charge(
        lot=board_home,
        kind="other_charge",
        amount_cents=900,
        description="Gate fob",
        actor=SYSTEM,
    )
    mailing = paper_statements.prepare(actor=w["manager"])
    papermail.record_mailed(mailing, actor=w["board"], mailed_on=TODAY)
    assert len(_fees(board_home)) == 1


def test_not_sent_and_mailed_before_the_start_day_charge_nothing(w):
    _fee(starts=TODAY + datetime.timedelta(days=30))
    first = paper_statements.prepare(actor=w["board"])
    papermail.record_mailed(first, actor=w["manager"], mailed_on=TODAY)
    assert not PaperMailFee.objects.unscoped("t").exists()
    _rule(paper_fee.FROM_RULE, days_ago(5).isoformat(), RESOLUTION)
    _rule("statements.paper_frequency", "quarterly")
    second = paper_statements.prepare(actor=w["board"])
    papermail.record_mailed(second, actor=w["manager"], discard=True)
    assert not PaperMailFee.objects.unscoped("t").exists()


def test_statements_left_off_the_documents_are_never_charged(w):
    _fee(documents=paper_fee.NEWSLETTERS)
    mailing = paper_statements.prepare(actor=w["board"])
    papermail.record_mailed(mailing, actor=w["manager"], mailed_on=TODAY)
    assert not PaperMailFee.objects.unscoped("t").exists()


def test_a_charge_that_cannot_post_never_blocks_the_mailing(w, monkeypatch):
    _fee()
    mailing = paper_statements.prepare(actor=w["board"])

    def refuse(**_kw):
        raise ledger.LedgerError("closed month")

    monkeypatch.setattr(ledger, "post_charge", refuse)
    event = papermail.record_mailed(mailing, actor=w["manager"], mailed_on=TODAY)
    assert event.mailed_on == TODAY
    assert not PaperMailFee.objects.unscoped("t").exists()
    assert AuditEvent.objects.filter(action="mailing.paper_fee_skipped").count() == 2


def test_owners_never_see_the_fee_records_only_the_charge(w):
    _fee()
    mailing = paper_statements.prepare(actor=w["board"])
    papermail.record_mailed(mailing, actor=w["manager"], mailed_on=TODAY)
    assert not PaperMailFee.objects.for_user(w["post"]).exists()
    assert (
        LedgerEntry.objects.for_user(w["post"])
        .filter(description__startswith="Paper mail fee")
        .count()
        == 1
    )
    # Another owner's charge stays out of sight (cross-owner).
    assert (
        not LedgerEntry.objects.for_user(w["emailed"])
        .filter(description__startswith="Paper mail fee")
        .exists()
    )


# --- Every fee-bearing letter says so ----------------------------------------------------


def test_each_charged_statement_prints_the_fee_in_the_email_box(w, client):
    _fee()
    mailing = paper_statements.prepare(actor=w["board"])
    client.force_login(w["manager"])
    text = pdf_text(client.get(reverse("paper_mail_letters", args=[mailing.pk])).content)
    assert text.count("Avoid the paper fee: get these by email") == 2
    assert text.count("added $2.00 to your account") == 2
    # Ed chose email (no login): his statement keeps the ordinary box.
    assert "Save the association money" in text
    page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert 'data-testid="paper-fee-expected"' in page and "$4.00" in page


def test_before_the_start_day_letters_say_when_the_fee_starts(w, client):
    start = TODAY + datetime.timedelta(days=30)
    _fee(starts=start)
    mailing = paper_statements.prepare(actor=w["board"])
    client.force_login(w["manager"])
    text = pdf_text(client.get(reverse("paper_mail_letters", args=[mailing.pk])).content)
    assert f"From {start:%B} {start.day}, {start.year}, each paper copy adds a $2.00 fee" in text


# --- Obvious to owners -------------------------------------------------------------------


def test_the_delivery_choice_shows_the_fee_on_the_paper_button(w, client):
    _fee()
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    page = client.get(reverse("notice_choice")).content.decode()
    assert 'data-testid="paper-fee-warning"' in page
    assert "($2.00 per statement or newsletter)" in page
    assert "also if you have not chosen email" in page
    assert "Until you choose email, the paper fee applies." in page
    profile = client.get(reverse("my_profile")).content.decode()
    assert 'data-testid="paper-fee-warning"' in profile


def test_no_warning_without_a_fee_or_for_owners_on_email(w, client):
    client.force_login(w["post"])
    assert (
        'data-testid="paper-fee-warning"' not in client.get(reverse("my_profile")).content.decode()
    )
    _fee()
    client.force_login(w["emailed"])
    assert (
        'data-testid="paper-fee-warning"' not in client.get(reverse("my_profile")).content.decode()
    )


def test_my_items_names_the_fee_until_the_owner_chooses(w):
    from core.my_items import items_for

    _fee()
    owner = make_member(lots=[LotFactory()])
    item = next(i for i in items_for(owner) if i.title.startswith("Choose how to get notices"))
    assert "$2.00 per statement or newsletter" in item.detail and item.tone == "warning"


# --- Newsletters -------------------------------------------------------------------------


def test_only_an_announcement_marked_optional_carries_the_fee(w):
    from comms import owner_comms, services

    _fee()
    comm = services.draft_mailed_announcement(
        title="Spring newsletter", body="Gardens and goings-on.", optional=True, actor=w["manager"]
    )
    assert comm.options["optional"] is True
    owner_comms.approve(comm, actor=w["board"])
    release = owner_comms.release_of(comm)
    assert release is not None and release.mailing_id
    mailing = Mailing.objects.unscoped("t").get(pk=release.mailing_id)
    assert paper_fee.document_of(mailing) == paper_fee.NEWSLETTERS
    plain = services.draft_mailed_announcement(
        title="Pond closed", body="The pond area is closed.", actor=w["manager"]
    )
    owner_comms.approve(plain, actor=w["board"])
    other = Mailing.objects.unscoped("t").get(pk=owner_comms.release_of(plain).mailing_id)
    assert paper_fee.document_of(other) == "letters" and not paper_fee.optional_for(other)


def test_the_optional_box_shows_only_while_the_fee_is_on(w, client):
    client.force_login(w["board"])
    assert 'name="optional_reading"' not in client.get(reverse("announcements")).content.decode()
    _fee()
    assert 'name="optional_reading"' in client.get(reverse("announcements")).content.decode()


def test_no_fee_is_a_complete_answer_in_the_setup_guide():
    """Blank (no fee) never holds up the board's setup; the documents choice
    has a default."""
    from community.rules import rules_needing_attention

    keys = {spec.key for spec in rules_needing_attention()}
    assert not keys & {paper_fee.FEE_RULE, paper_fee.FROM_RULE, paper_fee.DOCS_RULE}


# --- The notice period (owner 2026-12-17: turn it on in 60 days, warn until then) -------


def test_a_future_fee_warns_owners_on_the_dashboard_until_they_dismiss_it(w, client):
    start = TODAY + datetime.timedelta(days=60)
    _fee(starts=start)
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    page = client.get(reverse("home")).content.decode()
    assert 'data-testid="paper-fee-notice"' in page
    assert f"From {start:%B} {start.day}, {start.year}, paper costs $2.00" in page
    assert "Dismiss" in page
    response = client.post(
        reverse("mfa_reminder_dismiss", args=["paper_fee"]), {"next": reverse("home")}
    )
    assert response.status_code == 302
    assert 'data-testid="paper-fee-notice"' not in client.get(reverse("home")).content.decode()
    # My profile still says so after the dashboard warning is dismissed.
    assert 'data-testid="paper-fee-warning"' in client.get(reverse("my_profile")).content.decode()


def test_no_dashboard_warning_for_email_owners_or_once_the_fee_is_in_force(w, client):
    _fee(starts=TODAY + datetime.timedelta(days=60))
    client.force_login(w["emailed"])
    assert 'data-testid="paper-fee-notice"' not in client.get(reverse("home")).content.decode()
    client.force_login(w["post"])
    assert 'data-testid="paper-fee-notice"' in client.get(reverse("home")).content.decode()
    _rule(paper_fee.FROM_RULE, TODAY.isoformat(), RESOLUTION)
    assert 'data-testid="paper-fee-notice"' not in client.get(reverse("home")).content.decode()


def test_a_board_member_who_owns_a_home_sees_the_warning_without_dismiss(w):
    _fee(starts=TODAY + datetime.timedelta(days=60))
    member = make_member(board=True, lots=[LotFactory()])
    notice = paper_fee.dashboard_notice(member)
    assert notice is not None and notice["can_dismiss"] is False


# --- A paper statement every month, asked for by the owner (owner 2026-12-17) ------------


def _paper_owner_owing_nothing():
    lot = LotFactory(street_address="5 Example Lane\nAnytown, PA 19380")
    owner = make_member(lots=[lot])
    _profile(_person(owner), electronic_notice_consent=False, consent_changed_at=timezone.now())
    return lot, owner


def _letter_lots(groups):
    return {g["lot"].pk if hasattr(g["lot"], "pk") else g["lot"] for g in groups}


def test_an_owner_on_paper_can_ask_for_a_statement_every_month_and_pays_the_fee(w, client):
    _fee()
    lot, owner = _paper_owner_owing_nothing()
    period = paper_statements.current()
    assert lot.pk not in _letter_lots(paper_statements.recipients(period))  # owes nothing
    client.force_login(owner)
    page = client.get(reverse("my_profile")).content.decode()
    assert 'data-testid="statement-every"' in page
    assert "Mail me a statement every month, even when I owe nothing ($2.00 paper fee each)" in (
        page
    )
    response = client.post(
        reverse("my_profile"), {"section": "statement_every", "statement_every_month": "on"}
    )
    assert response.status_code == 302
    assert _profile(_person(owner)).statement_every_month
    event = AuditEvent.objects.filter(action="profile.updated").latest("pk")
    assert event.metadata["statement_every_month"] is True
    assert lot.pk in _letter_lots(paper_statements.recipients(period))
    assert paper_statements.asked_lots({lot.pk, w["lots"][0].pk}) == {lot.pk}
    mailing = paper_statements.prepare(actor=w["board"])
    papermail.record_mailed(mailing, actor=w["manager"], mailed_on=TODAY)
    assert len(_fees(lot)) == 1
    # Turned off again: back to statements only when something is owed.
    client.post(reverse("my_profile"), {"section": "statement_every"})
    assert not _profile(_person(owner)).statement_every_month


def test_the_every_month_choice_is_only_for_owners_on_paper(w, client):
    _lot, owner = _paper_owner_owing_nothing()
    client.force_login(owner)
    page = client.get(reverse("my_profile")).content.decode()
    # No fee set: offered without a price.
    assert "Mail me a statement every month, even when I owe nothing<" in page.replace(
        "</label>", "<"
    )
    client.force_login(w["emailed"])
    assert 'data-testid="statement-every"' not in client.get(reverse("my_profile")).content.decode()
    # The board already mails every paper home: nothing to ask for.
    _rule("statements.paper_every_home", "true")
    client.force_login(owner)
    assert 'data-testid="statement-every"' not in client.get(reverse("my_profile")).content.decode()
    # Someone who owns no home cannot set it.
    client.force_login(make_member())
    response = client.post(
        reverse("my_profile"), {"section": "statement_every", "statement_every_month": "on"}
    )
    assert response.status_code == 403
