"""The Annual Board Letter (D128): the facts sheet from the books (exact
cents), no personal data in it, the number check, drafting with a fake
Gemini (no network) and without a key, the board's approval and the signer's
fresh-MFA sign-off, the append-only published letter, the paper-mail PDF,
the multipart email and who may see what."""

from __future__ import annotations

import datetime
import io
import json
import time

import pytest
from django.core.exceptions import PermissionDenied
from django.db import InternalError, ProgrammingError, transaction
from django.urls import reverse

from audit.models import AuditEvent
from community import services as community
from community.models import Office
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core import approval_rules as ar
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access
from governance import letter_draft, letter_facts
from governance import presidents_letter as service
from governance.models_letter import (
    LetterState,
    PresidentsLetter,
    PublishedLetter,
    PublishedLetterDelivery,
)

pytestmark = pytest.mark.django_db

FY = 2025
SEED_DAY = datetime.date(2026, 11, 20)


def _fresh(client, user):
    """Signed in with an authenticator-app check just now (core.fresh_mfa)."""
    client.force_login(user)
    session = client.session
    session["account_authentication_methods_user"] = str(user.pk)
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time()}
    ]
    session.save()


def _president(user):
    with system_access("t"):
        person = user.person
    community.record_office(
        person=person, office=Office.PRESIDENT, start_date=days_ago(5), actor=SYSTEM
    )
    return person


@pytest.fixture(scope="module")
def letter_world(django_db_setup, django_db_blocker):
    """``_build()`` once per worker for this module (0.86.0: about 14 s each on
    the owner's PC, for every test), in a transaction rolled back at the
    module's end; each test runs in its own savepoint inside it, as
    core/tests/test_mode_switch_sweep.py does."""
    with django_db_blocker.unblock():
        atomic = transaction.atomic()
        atomic.__enter__()
        try:
            yield _build()
        finally:
            transaction.set_rollback(True)
            atomic.__exit__(None, None, None)


@pytest.fixture
def w(letter_world, db):
    """The module's world, its objects read afresh: a savepoint's rollback
    fires no signal, so roles cached on a login or a field a test changed in
    memory would otherwise reach the next test (as regression/scenarios'
    ``world`` fixture does)."""
    from core import policy

    policy.invalidate_roles()
    for obj in letter_world.values():
        for attr in ("_roles_cache", "_preview_roles_cache", "_board_matrix_cache"):
            obj.__dict__.pop(attr, None)
        obj.refresh_from_db()
    _asks(ar.OTHER)
    return dict(letter_world)


def _asks(approvers):
    """Whom the board asks to approve the letter: here another member (as High does), at
    first the one who wrote it may (D-ASK, test_its_writer_may_approve_it_at_first)."""
    ar._record(service.APPROVE_RULE, ar.APPROVERS, approvers, actor=None, how="t")
    ar.forget()


def _build() -> dict:
    """Two homes owned since before FY2025, a year of assessments (one home
    paid in full, one half), an adopted FY2025 budget, and the demo books
    (reserve interest, bank fees, insurance, transfers; FY2025 closed)."""
    from ledger import services as ledger
    from ledger.demo_books import seed
    from ledger.models import Budget, BudgetLine, BudgetStatus
    from operations.models import ExpenseCategory

    pres = make_member(board=True)
    other = make_member(board=True)
    lot_a = LotFactory(street_address="1 Alpha Way")
    lot_b = LotFactory(street_address="2 Bravo Way")
    owner_a = make_member()
    owner_b = make_member()
    with system_access("t"):
        pa, pb = owner_a.person, owner_b.person
    for person, lot in ((pa, lot_a), (pb, lot_b)):
        community.record_ownership(
            person=person, lot=lot, start_date=datetime.date(2024, 12, 1), actor=SYSTEM
        )
    community.set_rule(key="dues.monthly_cents", value="15000", citation="Decl. 6.1", actor=SYSTEM)
    for month in range(1, 13):
        ledger.post_monthly_assessments(year=FY, month=month, actor=SYSTEM)
    ledger.record_payment(
        lot=lot_a, amount_cents=180000, received_on=datetime.date(2025, 12, 15), actor=SYSTEM
    )
    ledger.record_payment(
        lot=lot_b, amount_cents=90000, received_on=datetime.date(2025, 6, 30), actor=SYSTEM
    )
    # Lines go on a draft (an adopted budget changes only by restatement, D115);
    # then it is marked adopted, as the ledger's own tests do.
    budget = Budget.objects.create(fiscal_year=FY, status=BudgetStatus.DRAFT)
    ins = ExpenseCategory.objects.create(code="5300", name="Insurance")
    fees = ExpenseCategory.objects.create(code="6100", name="Bank fees")
    BudgetLine.objects.create(
        budget=budget, kind="income", name="Assessments", income_source="assessments",
        annual_cents=360000,
    )  # fmt: skip
    BudgetLine.objects.create(
        budget=budget, kind="expense", name="Insurance", category=ins, annual_cents=360000
    )
    BudgetLine.objects.create(
        budget=budget, kind="expense", name="Bank fees", category=fees, annual_cents=12000
    )
    Budget.objects.filter(pk=budget.pk).update(
        status=BudgetStatus.ADOPTED, adopted_on=datetime.date(2024, 12, 10)
    )
    seed(today=SEED_DAY)
    return {
        "pres": pres,
        "other": other,
        "owner_a": owner_a,
        "owner_b": owner_b,
        "lot_a": lot_a,
        "lot_b": lot_b,
    }


def _facts(sheet) -> dict:
    return {i["key"]: i["value"] for s in sheet["sections"] for i in s["items"]}


# --- 1. Facts first -----------------------------------------------------------------------


def test_the_reserve_a_year_brought_in_is_its_own_figure(w, monkeypatch):
    """0.170.0 review BUG-002: books started inside the year said $0.00 at its start."""
    from ledger.books import funds, statements

    monkeypatch.setattr(funds, "books_start", lambda: datetime.date(FY, 6, 30))
    figures = dict.fromkeys(("opening", "transfers_in", "income", "expenses"), 0)
    figures |= {"brought_in": 5_000_000, "closing": 5_000_000}
    monkeypatch.setattr(statements, "reserve_activity", lambda *a, **k: figures)
    items = {i["key"]: i for i in letter_facts.reserves(letter_facts.Years.of(FY))}
    assert letter_facts.unavailable(items["reserve_start"])
    assert items["reserve_brought_in"]["value"] == "$50,000.00"
    assert letter_facts.day(funds.books_start()) in items["reserve_brought_in"]["label"]
    # Nothing held on that day is a figure too, and never the year's start (SIR-655).
    figures |= {"brought_in": 0, "closing": 0}
    items = {i["key"]: i for i in letter_facts.reserves(letter_facts.Years.of(FY))}
    assert letter_facts.unavailable(items["reserve_start"])
    assert items["reserve_brought_in"]["value"] == "$0.00"
    # Beside imported months the figure says that it holds them already (SIR-654).
    (item,) = letter_facts._reserve_brought_in(letter_facts.Years.of(FY), figures, imported=True)
    assert "is already in it" in item["label"]


def test_a_year_before_the_books_reads_no_reserve_of_zero(w):
    """#520 SIR-703: with no imported history it read $0.00 at the start and the end."""
    from ledger.books import funds

    opened = funds.books_start()
    assert opened is not None
    f = _facts(letter_facts.build(opened.year - 1))
    for key in ("reserve_start", "reserve_end", "reserve_added", "reserve_interest"):
        assert f[key] == "Not kept in the portal", key
    assert "reserve_above_minimum" not in f


def test_facts_sheet_values_from_the_books_exact_cents(w):
    sheet = letter_facts.build(FY)
    f = _facts(sheet)
    assert sheet["books_closed"] is True
    # Income: assessments 2 homes x 12 x $150.00 + reserve interest
    # sum(1800 + 7m, m=1..12) = 22,146 cents.
    assert f["income_budget"] == "$3,600.00"
    assert f["income_actual"] == "$3,821.46"
    # Spending: insurance 2 x $1,850.00, bank fees 12 x $12.00.
    assert f["spending_budget"] == "$3,720.00"
    assert f["spending_actual"] == "$3,844.00"
    assert f["largest_variances"] == [
        "Insurance: $3,700.00 against a budget of $3,600.00 ($100.00 over)",
        "Bank fees: $144.00 against a budget of $120.00 ($24.00 over)",
    ]
    # Reserves: $40,000.00 opening + $6,000.00 transfers + $221.46 interest.
    assert f["reserve_start"] == "$40,000.00"
    assert f["reserve_end"] == "$46,221.46"
    assert f["reserve_added"] == "$6,000.00"
    assert f["reserve_interest"] == "$221.46"
    # Operating: $3,600.00 income - $3,844.00 spending - $6,000.00 to reserves.
    assert f["operating_result"] == "$6,244.00"
    assert f["reserve_contributions"] == "$6,000.00"
    # Collections: home A paid in full, home B half.
    assert f["homes"] == "2"
    assert f["homes_current"] == "1"
    assert f["assessments_charged"] == "$3,600.00"
    assert f["assessments_collected"] == "$2,700.00"
    assert f["collection_rate"] == "75%"


# test_no_personal_data_in_the_sheet_of_the_demo_community: in
# community/tests/test_demo_coverage.py, on its one seed per module (0.86.0).


def test_titles_naming_a_home_are_left_out_and_edits_naming_people_refused(w):
    from governance.services import record_resolution

    record_resolution(
        kind="resolution", title="Fence variance at 1 Alpha Way",
        text="x", adopted_on=datetime.date(2025, 5, 1), actor=w["pres"],
    )  # fmt: skip
    record_resolution(
        kind="policy", title="Pool rules", text="x",
        adopted_on=datetime.date(2025, 6, 1), actor=w["pres"],
    )  # fmt: skip
    sheet = letter_facts.build(FY)
    f = _facts(sheet)
    assert f["resolutions_list"] == ["Pool rules"]
    assert sheet["left_out"] == 1
    letter = service.start(FY, actor=w["pres"])
    with system_access("t"):
        name = w["owner_a"].person.display_name
    with pytest.raises(service.LetterError, match="a person's name"):
        service.save_facts(letter, values={"homes": f"2, thanks {name}"}, actor=w["pres"])
    with pytest.raises(service.LetterError, match="an email address"):
        service.save_facts(letter, values={"homes": "ask x@example.com"}, actor=w["pres"])


def test_board_edits_the_facts_then_approves(w):
    letter = service.start(FY, actor=w["pres"])
    service.save_facts(
        letter, values={"homes": "2 homes"}, removed=["work_orders_completed"], actor=w["pres"]
    )
    letter.refresh_from_db()
    f = _facts(letter.facts)
    assert f["homes"] == "2 homes" and "work_orders_completed" not in f
    assert _facts(letter.computed_facts)["homes"] == "2"
    with pytest.raises(service.LetterError, match="Approve the facts"):
        service.draft(letter, tone="warm", length_words=600, notes="", actor=w["pres"])
    service.approve_facts(letter, actor=w["pres"])
    assert letter.state == LetterState.DRAFTING


def test_executive_meetings_and_resolutions_never_reach_the_sheet(w):
    from governance.models import Meeting, MeetingKind, MeetingStatus, Resolution

    exec_ = Meeting.objects.create(
        title="Executive session: litigation", kind=MeetingKind.EXECUTIVE,
        status=MeetingStatus.HELD, starts_at=datetime.datetime(2025, 4, 1, 19, tzinfo=datetime.UTC),
        created_by=w["pres"],
    )  # fmt: skip
    Resolution.objects.create(
        number="X-1", kind="resolution", title="Settle the counsel letter", text="x",
        adopted_on=datetime.date(2025, 4, 1), meeting=exec_, recorded_by=w["pres"],
    )  # fmt: skip
    text = json.dumps(letter_facts.build(FY))
    assert "counsel letter" not in text and "litigation" not in text
    f = _facts(letter_facts.build(FY))
    assert f["meetings_held"] == "0" and f["resolutions_adopted"] == "0"


# --- 2. Drafting --------------------------------------------------------------------------


def _ready(w):
    letter = service.start(FY, actor=w["pres"])
    service.approve_facts(letter, actor=w["pres"])
    return letter


def test_number_validation_flags_an_invented_figure(w):
    letter = _ready(w)
    good = "## The year in review\nWe collected $2,700.00, which is 75% of the $3,600.00 due."
    assert letter_draft.check_numbers(good, letter.facts) == []
    # Formatting differences are allowed: whole dollars, no symbol.
    assert letter_draft.check_numbers("Reserves reached $46,221 and 3600.", letter.facts) == []
    bad = "Reserves grew to $50,000.00 and 12 homes repainted; 75% collected in FY2025."
    assert letter_draft.check_numbers(bad, letter.facts) == ["$50,000.00", "12"]
    html = str(letter_draft.highlighted(bad, ["$50,000.00", "12"]))
    assert '<mark class="unverified"' in html and "$50,000.00</mark>" in html


def test_no_key_drafts_from_the_template(w, monkeypatch):
    def no_network(*a, **k):
        raise AssertionError("no network without a key")

    monkeypatch.setattr("urllib.request.urlopen", no_network)
    letter = _ready(w)
    result = service.draft(letter, tone="warm", length_words=600, notes="", actor=w["pres"])
    assert result["source"] == "template" and result["fallback"]
    letter.refresh_from_db()
    assert letter_draft.missing_headings(letter.body) == []
    assert service.unverified(letter) == []
    assert "$46,221.46" in letter.body


class FakeGemini:
    """Answers generateContent like Gemini; records what was sent."""

    def __init__(self, text):
        self.text, self.sent = text, []

    def __call__(self, req, timeout=None):
        self.sent.append((req.full_url, dict(req.header_items()), json.loads(req.data)))
        body = json.dumps({"candidates": [{"content": {"parts": [{"text": self.text}]}}]})
        return _Resp(body.encode())


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


AI_TEXT = (
    "## The year in review\nIt was a calm year.\n\n## Our finances\n"
    "We collected **$2,700.00** and reserves reached $46,221.46.\n\n"
    "## Looking ahead\nMore of the same, and $9,999.00 for paving.\n\n## Thank you\nThanks!"
)


def test_ai_draft_sends_only_the_facts_and_flags_invented_numbers(w, settings, monkeypatch):
    settings.GEMINI_API_KEY = "test-key-not-real"
    fake = FakeGemini(AI_TEXT)
    monkeypatch.setattr("core.ai.urllib.request.urlopen", fake)
    letter = _ready(w)
    result = service.draft(
        letter, tone="upbeat", length_words=400, notes="Thank the garden club.", actor=w["pres"]
    )
    assert result["source"] == "ai"
    assert result["unverified"] == ["$9,999.00"]
    (url, headers, body) = fake.sent[0]
    assert "key=" not in url and headers.get("X-goog-api-key") == "test-key-not-real"
    sent = json.dumps(body)
    with system_access("t"):
        people = [w[k].person for k in ("owner_a", "owner_b", "pres", "other")]
    for p in people:
        assert p.display_name not in sent and p.email not in sent
        assert p.user.email not in sent
    assert "Alpha Way" not in sent and "Bravo Way" not in sent
    facts = json.loads(body["contents"][0]["parts"][0]["text"].split("\n", 1)[1])
    assert facts == letter_facts.for_ai(letter.facts)
    assert "upbeat" in body["systemInstruction"]["parts"][0]["text"]
    assert "garden club" in body["systemInstruction"]["parts"][0]["text"]
    letter.refresh_from_db()
    assert "**" not in letter.body
    # The audit has ids and counts only.
    event = AuditEvent.objects.filter(action="letter.drafted").latest("id")
    assert set(event.metadata) <= {"letter_id", "source", "unverified", "fallback"}
    assert "9,999" not in json.dumps(event.metadata)


def test_ai_failure_falls_back_to_the_template(w, settings, monkeypatch):
    import urllib.error

    settings.GEMINI_API_KEY = "test-key-not-real"

    def refuse(req, timeout=None):
        raise urllib.error.URLError("down")

    monkeypatch.setattr("core.ai.urllib.request.urlopen", refuse)
    letter = _ready(w)
    result = service.draft(letter, tone="warm", length_words=600, notes="", actor=w["pres"])
    assert result["source"] == "template" and "could not be reached" in result["fallback"]


def test_the_ai_draft_is_written_on_the_worker(client, w, settings, monkeypatch):
    """Gemini can take 90 seconds (owner 2026-12-04): the page queues the
    draft, shows "Waiting for Gemini…" and hides the form; a double press is
    one run; the worker writes it as the president; others cannot watch."""
    from unittest import mock

    from core import background
    from core.models import BackgroundRun

    settings.GEMINI_API_KEY = "test-key-not-real"
    fake = FakeGemini(AI_TEXT)
    monkeypatch.setattr("core.ai.urllib.request.urlopen", fake)
    letter = _ready(w)
    client.force_login(w["pres"])
    url = reverse("presidents_letter_action", args=[letter.pk, "draft"])
    data = {"tone": "warm", "length_words": "600", "notes": "", "use_ai": "1", "run_key": "t1"}
    with mock.patch("core.background._defer"):
        response = client.post(url, data)
        client.post(url, data)  # double press
        client.post(url, {**data, "run_key": "t2"})  # a new press while it runs
    assert response["Location"].endswith("#draft-run")
    assert fake.sent == []  # nothing sent to Gemini inside the request
    run = BackgroundRun.objects.get(kind=service.DRAFT_RUN)
    page = client.get(reverse("presidents_letter", args=[letter.pk])).content.decode()
    assert "data-poll=" in page and "Writing the draft with AI" in page
    assert url not in page  # no second draft button while it runs
    assert background.execute(run.pk) == "done" and len(fake.sent) == 1
    run.refresh_from_db()
    assert run.message.startswith("Draft written with AI")
    letter.refresh_from_db()
    assert letter.draft_source == "ai"
    assert AuditEvent.objects.filter(action="letter.drafted", actor=w["pres"]).exists()
    client.force_login(w["owner_a"])
    assert client.get(reverse("background_status", args=[run.pk])).status_code == 404


def test_a_refused_ai_draft_is_not_queued(client, w, settings):
    from core.models import BackgroundRun

    settings.GEMINI_API_KEY = "test-key-not-real"
    letter = _ready(w)
    with system_access("t"):
        name = w["owner_b"].person.display_name
    client.force_login(w["pres"])
    client.post(
        reverse("presidents_letter_action", args=[letter.pk, "draft"]),
        {"tone": "warm", "length_words": "600", "notes": f"Thank {name}", "use_ai": "1"},
    )
    assert not BackgroundRun.objects.exists()
    client.force_login(w["owner_a"])
    response = client.post(
        reverse("presidents_letter_action", args=[letter.pk, "draft"]),
        {"tone": "warm", "length_words": "600", "notes": "", "use_ai": "1"},
    )
    assert response.status_code in (403, 404) and not BackgroundRun.objects.exists()


def test_notes_naming_an_owner_are_refused(w):
    letter = _ready(w)
    with system_access("t"):
        name = w["owner_b"].person.display_name
    with pytest.raises(service.LetterError, match="never sees owner data"):
        service.draft(letter, tone="warm", length_words=600, notes=f"Thank {name}", actor=w["pres"])


# --- 3. Approval and sign-off -------------------------------------------------------------


def _approved(w):
    _president(w["pres"])
    letter = _ready(w)
    service.draft(letter, tone="warm", length_words=600, notes="", use_ai=False, actor=w["pres"])
    service.send_for_approval(letter, actor=w["pres"])
    with pytest.raises(service.LetterError, match="Another board member"):
        service.decide(letter, decision="approve", actor=w["pres"])
    service.decide(letter, decision="approve", actor=w["other"])
    letter.refresh_from_db()
    assert letter.state == LetterState.APPROVED
    return letter


def test_unverified_numbers_block_sending(w):
    _president(w["pres"])
    letter = _ready(w)
    service.draft(letter, tone="warm", length_words=600, notes="", use_ai=False, actor=w["pres"])
    service.save_text(
        letter, title=letter.title, body=letter.body + "\n\nWe planted 300 trees.",
        actor=w["pres"],
    )  # fmt: skip
    with pytest.raises(service.LetterError, match="300 is not in the facts sheet"):
        service.send_for_approval(letter, actor=w["pres"])


def test_signature_from_the_president_else_the_boards_choice(w):
    letter = _ready(w)
    assert service.signer(letter) == (None, "")
    with system_access("t"):
        other = w["other"].person
    service.choose_signer(letter, person_id=other.pk, actor=w["pres"])
    letter.refresh_from_db()
    assert (
        service.signature(letter) == f"{other.display_name}, Board member, on behalf of the Board"
    )
    person = _president(w["pres"])
    assert service.signature(letter) == f"{person.display_name}, President, on behalf of the Board"
    with pytest.raises(service.LetterError, match="president signs"):
        service.choose_signer(letter, person_id=other.pk, actor=w["pres"])


def test_changing_approved_text_needs_a_new_approval(w):
    letter = _approved(w)
    service.save_text(letter, title=letter.title, body=letter.body + "\n\nP.S.", actor=w["other"])
    letter.refresh_from_db()
    assert letter.state == LetterState.DRAFTING and service.current_approval(letter) is None


def test_sign_needs_the_signer_and_a_fresh_second_factor(client, w):
    letter = _approved(w)
    url = reverse("presidents_letter_sign", args=[letter.pk])
    client.force_login(w["other"])
    assert client.get(url).status_code == 404  # not the signer
    client.force_login(w["pres"])
    assert client.get(url).status_code == 200  # no fresh check (D168)
    response = client.post(url)
    assert response.status_code == 302, response.content[:500]
    published = PublishedLetter.objects.unscoped("test").get()
    assert service.verify(published)
    letter.refresh_from_db()
    assert letter.state == LetterState.PUBLISHED
    with pytest.raises(service.LetterError, match="published"):
        service.save_text(letter, title="x", body="y", actor=w["pres"])


def test_a_stale_sign_off_after_the_letter_went_back_is_refused(w):
    """Aikido #40: the checks run again under the letter's lock."""
    from governance.models import PresidentsLetter

    letter = _approved(w)
    stale = PresidentsLetter.objects.unscoped("test").get(pk=letter.pk)
    PresidentsLetter.objects.unscoped("test").filter(pk=letter.pk).update(
        state=LetterState.BOARD_REVIEW
    )
    with pytest.raises(service.LetterError, match="changed meanwhile"):
        service.sign_and_publish(stale, actor=w["pres"])
    assert not PublishedLetter.objects.unscoped("test").exists()


def _publish(w, client):
    letter = _approved(w)
    _fresh(client, w["pres"])
    client.post(reverse("presidents_letter_sign", args=[letter.pk]))
    return PublishedLetter.objects.unscoped("test").get()


# --- 4. Publish ---------------------------------------------------------------------------


def test_published_letter_is_append_only(client, w):
    published = _publish(w, client)
    with pytest.raises(AppendOnlyError):
        published.title = "Changed"
        published.save()
    with pytest.raises(AppendOnlyError):
        PublishedLetter.objects.unscoped("test").filter(pk=published.pk).update(title="x")
    with pytest.raises((InternalError, ProgrammingError)), transaction.atomic():
        PublishedLetter.objects.unscoped("test").raw(
            "UPDATE governance_publishedletter SET title = 'x' RETURNING id"
        )[0]
    published.refresh_from_db()
    assert published.title != "Changed"
    assert published.sha256 == service.sha256(
        service.letter_text(published.title, published.body, published.signature)
    )


def test_published_pdf_is_filed_for_owners_and_paper_mail_prepared(client, w):
    from comms.models import Mailing
    from documents.models import Visibility

    published = _publish(w, client)
    doc = published.document
    assert doc.visibility == Visibility.OWNERS and doc.folder.name == "Annual letters"
    data = b"".join(published.version.file.open("rb").chunks())
    assert data.startswith(b"%PDF") and service.sha256 is not None
    import hashlib

    assert hashlib.sha256(data).hexdigest() == published.pdf_sha256
    assert b"President" in data
    # Nobody consented to email notices: both homes get paper.
    with system_access("t"):
        mailing = Mailing.objects.get(pk=published.mailing_id)
    assert mailing.letters_count == 2 and published.paper_letters == 2
    assert mailing.subject == published.title and "on behalf of the Board" in mailing.body


def test_email_is_multipart_and_sent_once(client, w, mailoutbox):
    community.update_my_profile(user=w["owner_a"], electronic_notice_consent=True)
    published = _publish(w, client)
    mailoutbox.clear()
    result = service.send_emails(published.pk)
    assert result == {"emailed": 1, "paper": 1}
    message = mailoutbox[0]
    assert message.to == [w["owner_a"].email]
    assert "$46,221.46" in message.body and published.signature in message.body
    html, mime = message.alternatives[0]
    assert mime == "text/html" and "<h3>Our finances</h3>" in html
    assert "<script" not in html
    assert service.send_emails(published.pk)["skipped"] is True
    assert len(mailoutbox) == 1
    assert PublishedLetterDelivery.objects.get().emailed == 1


def test_owner_sees_the_published_letter_on_the_dashboard_and_in_documents(client, w):
    client.force_login(w["owner_a"])
    assert b"dash-letter" not in client.get(reverse("home")).content
    published = _publish(w, client)
    client.force_login(w["owner_a"])
    page = client.get(reverse("home")).content.decode()
    from django.utils.html import escape

    assert "dash-letter" in page and escape(published.title) in page
    assert client.get(reverse("document_download", args=[published.document_id])).status_code == 200
    # On the home hub (D162, was What's happening), once, never under the closed More.
    assert page.count('data-testid="dash-letter"') == 1
    assert page.index('data-testid="what-you-need"') < page.index('data-testid="dash-letter"')
    if 'data-testid="more-home"' in page:
        more = page.split('data-testid="more-home"', 1)[1].split("</details>", 1)[0]
        assert 'data-testid="dash-letter"' not in more


# --- Authorization and audit --------------------------------------------------------------


@pytest.mark.parametrize(
    "name,args,method",
    [
        ("presidents_letters", [], "get"),
        ("presidents_letter", ["pk"], "get"),
        ("presidents_letter_action", ["pk", "draft"], "post"),
        ("presidents_letter_sign", ["pk"], "get"),
        ("presidents_letter_pdf", ["pk"], "get"),
    ],
)
def test_owners_and_the_manager_never_open_the_letter_pages(client, w, name, args, method):
    from community.models import Role

    letter = service.start(FY, actor=w["pres"])
    manager = make_member(roles=[Role.MANAGER])
    url = reverse(name, args=[letter.pk if a == "pk" else a for a in args])
    for user in (w["owner_a"], manager):
        client.force_login(user)
        response = getattr(client, method)(url)
        assert response.status_code in (403, 404), (name, response.status_code)


def test_services_refuse_owners(w):
    letter = service.start(FY, actor=w["pres"])
    with pytest.raises(PermissionDenied):
        service.start(FY, actor=w["owner_a"])
    with pytest.raises(PermissionDenied):
        service.decide(letter, decision="approve", actor=w["owner_a"])


def test_board_pages_load_and_say_what_is_sent(client, w):
    client.force_login(w["pres"])
    response = client.post(reverse("presidents_letters"), {"fiscal_year": FY})
    letter = PresidentsLetter.objects.unscoped("test").get()
    assert response["Location"] == reverse("presidents_letter", args=[letter.pk])
    page = client.get(response["Location"]).content.decode()
    assert "sends only the approved facts sheet" in page
    assert "$46,221.46" in page
    assert client.get(reverse("presidents_letters")).status_code == 200
    service.approve_facts(letter, actor=w["pres"])
    client.post(
        reverse("presidents_letter_action", args=[letter.pk, "draft"]),
        {"tone": "warm", "length_words": "600", "notes": ""},
    )
    page = client.get(reverse("presidents_letter", args=[letter.pk])).content.decode()
    assert "Every number is in the facts sheet" in page
    pdf = client.get(reverse("presidents_letter_pdf", args=[letter.pk]))
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")


def test_its_writer_may_approve_it_at_first(w, client):
    """D-ASK: no communication needs a second approval; High asks for one as before."""
    assert ar.preset(service.APPROVE_RULE, ar.APPROVERS, ar.MEDIUM) == ar.ONE
    assert ar.preset(service.APPROVE_RULE, ar.APPROVERS, ar.HIGH) != ar.ONE
    _asks(ar.ONE)
    _president(w["pres"])
    letter = _ready(w)
    service.draft(letter, tone="warm", length_words=600, notes="", use_ai=False, actor=w["pres"])
    service.send_for_approval(letter, actor=w["pres"])
    url = reverse("presidents_letter_action", args=[letter.pk, "decide"])
    said = {"decision": "approve"}
    client.force_login(w["pres"])
    client.post(url, said)  # never without the check that it's them
    letter.refresh_from_db()
    assert letter.state == LetterState.BOARD_REVIEW
    _fresh(client, w["pres"])
    client.post(url, said)
    letter.refresh_from_db()
    assert letter.state == LetterState.APPROVED


def test_my_items_ask_the_board_to_write_approve_and_sign(w):
    from core.my_items import items_for

    titles = [i.title for i in items_for(w["pres"])]
    assert f"Write the Annual Board Letter for {FY}" in titles
    assert not [i for i in items_for(w["owner_a"]) if "President" in i.title]
    _president(w["pres"])
    letter = _ready(w)
    service.draft(letter, tone="warm", length_words=600, notes="", use_ai=False, actor=w["pres"])
    service.send_for_approval(letter, actor=w["pres"])
    assert f"Approve the Annual Board Letter for {FY}" in [i.title for i in items_for(w["other"])]
    assert f"Approve the Annual Board Letter for {FY}" not in [
        i.title for i in items_for(w["pres"])
    ]
    # Decisions waiting for you (D134): one item, decided on its page, never in a batch.
    from core import batch_decisions, decisions

    rows = [r for r in decisions.waiting(w["other"]) if r["kind"] == "presidents_letter"]
    assert [r["target_id"] for r in rows] == [letter.pk]
    assert rows[0]["url"] == reverse("presidents_letter", args=[letter.pk])
    assert not batch_decisions.KINDS["presidents_letter"].batch
    assert not [r for r in decisions.waiting(w["pres"]) if r["kind"] == "presidents_letter"]
    with pytest.raises(batch_decisions.BatchError, match="decided on its own"):
        batch_decisions.record_all(
            [batch_decisions.Decision("presidents_letter", letter.pk, "approve")],
            fresh=True,
            actor=w["other"],
            sensitive_fresh=True,
        )
    service.decide(letter, decision="approve", actor=w["other"])
    assert f"Sign the Annual Board Letter for {FY}" in [i.title for i in items_for(w["pres"])]


def test_audit_metadata_has_ids_and_counts_only(client, w):
    community.update_my_profile(user=w["owner_a"], electronic_notice_consent=True)
    published = _publish(w, client)
    service.send_emails(published.pk)
    events = AuditEvent.objects.filter(action__startswith="letter.")
    assert {e.action for e in events} >= {
        "letter.started",
        "letter.facts_approved",
        "letter.drafted",
        "letter.sent_for_approval",
        "letter.decided",
        "letter.published",
        "letter.emailed",
    }
    blob = json.dumps([e.metadata for e in events])
    assert "$" not in blob and "@" not in blob and "Alpha" not in blob
    with system_access("t"):
        assert w["pres"].person.display_name not in blob


def test_person_factory_names_are_caught_by_the_guard():
    person = PersonFactory(display_name="Robin Example")
    terms = letter_facts.personal_terms()
    assert letter_facts.find_personal("Thanks, Robin Example!", terms) == ["a person's name"]
    assert letter_facts.find_personal("Balance $1,234,567.00", terms) == []
    assert letter_facts.find_personal("Call 6105551234", terms) == ["an account or phone number"]
    assert person.pk


def test_a_phone_number_written_with_spaces_or_brackets_is_caught():
    """CodeRabbit sweep (governance): formatted numbers never reach the AI."""
    terms = {"names": set(), "addresses": set(), "emails": set()}
    for text in (
        "Call (610) 555-1234 for details",
        "(610)555-1234",
        "610.555.1234",
        "+1 610 555 1234",
        # From abroad, and account numbers written in groups (#514).
        "Call +44 20 7946 0958",
        "Call +44 (0)20 7946 0958",
        "Call 0044 20 7946 0958",
        "+49 30/1234567",
        "Account 125 000 1234",
        "acct. no. 12-3456-789",
        "routing number: 031 000 503",
        "the card is 4111 1111 1111 1111",
        # A bank's name, a bracket or a dash before the number (0.171.1 review EXP-001).
        "Our account at First Bank 1234 5678 90 was closed",
        "account (First Bank) 1234 5678 90",
        "account at Lakeview Bank\n1234 5678 90",
        "account 1234\u20145678",
    ):
        assert letter_facts.find_personal(text, terms) == ["an account or phone number"], text
    for text in (
        "Dues are $1,234,567.00",
        "Meeting on 2026-12-21",
        "Lot 12 of 44",
        "125 000 1234",
        "The reserve account 2026-12-31 balance",
        "The operating account 2025-2026",
        "The operating account 2025 2026 2027",
        "Reserve account $125,000.00 and $43,000.00",
        "Costs rose +12 percent, then +3 percent",
        "Change: +4 250 and +1 100",
        "Account 6100: 12 bills",
        "Compare the reserve account 2026-01-01 - 2026-06-30 with last year",
        "account review 01-01-2026 - 06-30-2026",
        "Reserve account 2025-26 - 2026-27",
    ):
        assert letter_facts.find_personal(text, terms) == [], text


def test_a_number_from_abroad_and_a_grouped_account_number_are_caught_and_figures_are_not():
    """Catch-up #514: a plus sign and country code, or a word such as account before digits
    in groups, says what the number is; plain figures, years and dates stay allowed."""
    terms = {"names": set(), "addresses": set(), "emails": set()}
    for text in (
        "Call +44 20 7946 0958",
        "+49 (0)30 901820",
        "(+33) 1 42 68 53 00",
        "Account 1234 5678",
        "Acct. no. 12-3456-789",
        "routing number 031 000 053",
        "Card 4000 0012 3456 7899",
        "Account:\n1234 5678",
        "Account number:\r\n\r\n1234 5678",
        "accounts 1234 5678",
        "Account 1234 \u2013 5678",
    ):
        assert letter_facts.find_personal(text, terms) == ["an account or phone number"], text
    for text in (
        "The reserve account 2026-2027 plan",
        "Operating account on 2026-12-31",
        "Reserve account $12,500 in 2026",
        "Reserve account 2026 125,000 total",
        "Account 4010 for 2026",
        "Accounts past due:\n2024 12\n2025 10",
        "Reserve account on 2026 \u2013 12 \u2013 31",
        "Up by +12 percent, +1,250 in all",
        "Mowed 120 450 300 square feet",
    ):
        assert letter_facts.find_personal(text, terms) == [], text
    sheet = {
        "sections": [
            {
                "items": [
                    {"label": "Resolutions", "value": ["Close account 1234 5678", "Paint the sign"]}
                ]
            }
        ]
    }
    assert letter_facts.redact(sheet, terms) == 1
    assert sheet["sections"][0]["items"][0]["value"] == ["Paint the sign"]


def test_facts_sheet_buttons_are_one_action_row_and_fields_share_an_edge(client, w):
    """Owner, 2026-11-29: approve, save and compute again sit in one
    .form-actions row in that order; each figure is a standard .field."""
    import re

    letter = service.start(FY, actor=w["pres"])
    client.force_login(w["pres"])
    page = client.get(reverse("presidents_letter", args=[letter.pk])).content.decode()
    row = re.search(r'<div class="form-actions facts-actions"[^>]*>(.*?)</div>', page, re.S)
    assert row, "the facts sheet buttons are not in one action row"
    labels = re.findall(r"<button[^>]*>(.*?)</button>", row.group(1), re.S)
    assert labels == ["Approve the facts sheet", "Save the facts sheet", "Compute again"]
    assert page.count("Approve the facts sheet</button>") == 1
    # Each button still posts the form it always did.
    for form_id, action in (
        ("facts-form", "facts"),
        ("facts-approve", "approve_facts"),
        ("facts-refresh", "refresh"),
    ):
        url = reverse("presidents_letter_action", args=[letter.pk, action])
        assert f'id="{form_id}" action="{url}"' in page
        assert f'form="{form_id}"' in row.group(1)
    # No definition-list indent. D-REWORK (owner 2026-12-15, "This is also a mess"): one table
    # row per fact, its label tied to its box, then the Leave out box and the source.
    assert '<dl class="facts">' not in page
    assert re.search(
        r'<tr data-testid="fact-row">\s*<th scope="row" class="fact"><label for="v-([^"]+)">'
        r'.*?<input id="v-\1".*?name="drop-\1"',
        page,
        re.S,
    )
    assert "Leave out" in page


def test_the_letter_is_called_the_annual_board_letter_everywhere_people_read():
    """Owner 2026-12-07: "Change it to 'Annual Board Letter'". No page, email,
    help text, manual or display string still says "President's letter" (the
    URL names and the model keep their names)."""
    import pathlib
    import re

    root = pathlib.Path(__file__).resolve().parents[2]
    old = re.compile(r"president(?:'|\u2019)?s letter", re.IGNORECASE)
    places = [root / "templates", root / "docs" / "manual", root / "docs" / "emails.md"]
    places += [root / app for app in ("core", "governance", "comms", "community", "ledger")]
    found = []
    for place in places:
        files = [place] if place.is_file() else place.rglob("*")
        for path in files:
            if path.suffix not in (".py", ".html", ".txt", ".md") or "migrations" in path.parts:
                continue
            if path.name == "test_presidents_letter.py":
                continue
            text = path.read_text(encoding="utf-8")
            found += [f"{path.relative_to(root)}" for _ in old.finditer(text)]
    assert not found, sorted(set(found))


def test_one_word_names_and_legal_names_are_caught_but_not_surnames_alone():
    """Aikido #62 (owner 2026-12-16)."""
    PersonFactory(display_name="Marisol", legal_name="")
    PersonFactory(display_name="Jo Quill", legal_name="Josephine Quillfeather")
    terms = letter_facts.personal_terms()
    assert letter_facts.find_personal("Thanks to Marisol for the plants", terms) == [
        "a person's name"
    ]
    assert letter_facts.find_personal("Josephine Quillfeather led the cleanup", terms) == [
        "a person's name"
    ]
    assert letter_facts.find_personal("The Quillfeathers hosted it", terms) == []


def test_a_fact_the_records_cannot_give_can_still_be_typed(w, client):
    """0.113 review BUG-001: a fact shown as a note ("Not in the imported history") keeps an
    Enter it box; saving the sheet with the box empty keeps the note, a typed value replaces it."""
    letter = service.start(FY, actor=w["pres"])
    item = next(
        i
        for s in letter.facts["sections"]
        for i in s["items"]
        if i.get("kind") not in ("list", "money", "count", "percent")
    )
    key = item["key"]
    service.save_facts(
        letter, values={key: letter_facts.NOT_IN_HISTORY}, removed=[], actor=w["pres"]
    )
    _fresh(client, w["pres"])
    page = client.get(reverse("presidents_letter", args=[letter.pk])).content.decode()
    assert 'data-testid="fact-unavailable"' in page
    assert f'<summary>Enter it</summary><label for="v-{key}" class="sr-only">' in page
    url = reverse("presidents_letter_action", args=[letter.pk, "facts"])
    client.post(url, {f"v-{key}": ""})
    letter.refresh_from_db()
    assert _facts(letter.facts)[key] == letter_facts.NOT_IN_HISTORY
    client.post(url, {f"v-{key}": "Closed March 3"})
    letter.refresh_from_db()
    assert _facts(letter.facts)[key] == "Closed March 3"


def test_the_sender_sees_approve_when_the_rule_lets_them_finish_alone(w, client, monkeypatch):
    """CodeRabbit sweep (governance): a one-person rule or setup mode offers
    the sender the Approve button; otherwise only another board member."""
    from core import approval_rules

    _president(w["pres"])
    letter = _ready(w)
    service.draft(letter, tone="warm", length_words=600, notes="", use_ai=False, actor=w["pres"])
    service.send_for_approval(letter, actor=w["pres"])
    client.force_login(w["pres"])
    url = reverse("presidents_letter", args=[letter.pk])
    assert client.get(url).context["can_approve"] is False
    monkeypatch.setattr(approval_rules, "starter_could_finish", lambda key, actor, **kw: True)
    assert client.get(url).context["can_approve"] is True
