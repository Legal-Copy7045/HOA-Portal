"""The masked production copy (D132): the masker.

A "production-like" database is seeded with known fake-real values (all
fictional, as every value in this repository), masked in place, and then
every row of every table is searched for them. Also: every text field is
classified, the same person maps to the same fictional person within a copy
and differently across copies, amounts and structure are kept, secret
ballots are untouched and unlinkable, and the masker refuses anything but a
copy."""

from __future__ import annotations

import datetime
import hashlib
import io

import pytest
from django.core.files.storage import InMemoryStorage
from django.db import connection, transaction
from django.utils import timezone

from community.models import ContactProfile, Lot, Person
from community.tests.factories import LotFactory, PersonFactory, UserFactory, make_member
from core import maskcopy
from core import maskcopy_fields as F
from core.scoping import system_access

pytestmark = pytest.mark.django_db

# Known values standing in for real production data (fictional).
REAL = {
    "name": "Margaret Wintergreen-Realperson",
    "email": "margaret.realperson@realmail.example.org",
    "name2": "Bartholomew Quillfeather",
    "email2": "bart.quill@roofmail.example.org",
    "phone": "215-555-0141",
    "street": "Wintergreen Hollow Road",
    "mail_address": "77 Distantfarm Avenue\nFarawayburg, NJ 08001",
    "mail_city": "Farawayburg",
    "vendor": "Quillfeather Roofing Partners",
    "arc_text": "Cedar fence for the Realperson family along the back line",
    "violation": "Trailer parked on the lawn by the Quillfeather household",
    "ip": "203.0.113.77",
    "stripe": "evt_REALSTRIPEEVENT12345",
}


def _all_text() -> str:
    """Every row of every table in the database, as text (what a dump holds)."""
    out = []
    with connection.cursor() as c:
        c.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND table_type = 'BASE TABLE'"
        )
        for (table,) in c.fetchall():
            c.execute(f'SELECT t::text FROM "{table}" t')  # nosec B608
            out += [r[0] for r in c.fetchall()]
    return "\n".join(out)


@pytest.fixture(autouse=True)
def _fictional_exchange(monkeypatch):
    """The repository may hold only fictional (555) phone numbers, so these tests
    plant 555 numbers as the stand-ins for real ones and give the copy another
    fictional exchange (owner 2026-12-01)."""
    monkeypatch.setattr(maskcopy, "FICTIONAL_EXCHANGE", "556")


@pytest.fixture
def production(settings):
    """A small production-like dataset holding the REAL values."""
    from allauth.mfa.models import Authenticator  # noqa: F401
    from django.contrib.sessions.backends.db import SessionStore

    from arc.models import ArcRequest, SignoffRequest
    from audit.models import AuditEvent, AuditEventNetwork
    from audit.services import record_event
    from community.tests.factories import enroll_totp
    from compliance.models import Violation
    from core.models import CredentialChange
    from documents.models import Attachment
    from ledger.models import LedgerEntry
    from operations.models import InsuranceClaim, Vendor

    with system_access("test seed"):
        lot1 = LotFactory(number=12, street_address=f"12 {REAL['street']}")
        lot2 = LotFactory(number=14, street_address=f"14 {REAL['street']}")
        user = UserFactory(email=REAL["email"])
        enroll_totp(user)
        person = PersonFactory(display_name=REAL["name"], email=REAL["email"], user=user)
        other = PersonFactory(display_name=REAL["name2"], email=REAL["email2"])
        ContactProfile.objects.create(
            person=person,
            phone=REAL["phone"],
            mailing_address=REAL["mail_address"],
            mail_street=f"77 {REAL['street']}",
            mail_city=REAL["mail_city"],
            mail_zip="08001",
        )
        Vendor.objects.create(
            name=REAL["vendor"],
            contact_name=REAL["name2"],
            email=REAL["email2"],
            phone=REAL["phone"],
        )
        arc = ArcRequest.objects.create(
            lot=lot1, applicant=person, title="Fence for Realperson", description=REAL["arc_text"]
        )
        SignoffRequest.objects.create(
            arc_request=arc,
            created_by=user,
            name=REAL["name2"],
            address=f"14 {REAL['street']}",
            email=REAL["email2"],
        )
        Violation.objects.create(
            lot=lot2, category="parking", description=REAL["violation"], reported_by=user
        )
        for kind, cents in (("assessment", 25000), ("other_charge", 1234), ("late_fee", 2500)):
            LedgerEntry.objects.create(
                lot=lot1,
                posted_on=datetime.date(2026, 1, 1),
                kind=kind,
                period="2026-01" if kind == "assessment" else "",
                amount_cents=cents,
                description=f"Check from {REAL['name']}",
            )
        Attachment.objects.create(
            owner_type="arc_request",
            owner_id=str(arc.pk),
            file="uploads/margaret-realperson-id.jpg",
            original_filename="margaret-realperson-id.jpg",
            content_type="image/jpeg",
            size=99999,
            sha256="0" * 64,
            scan_result="clean",
            uploaded_by=user,
        )
        InsuranceClaim.objects.create(
            carrier="Example Mutual",
            incident_on=datetime.date(2026, 3, 1),
            description=REAL["violation"],
            created_by=user,
            policy_number=REAL["stripe"],
            adjuster_name=REAL["name2"],
            adjuster_contact=REAL["email2"],
        )
        CredentialChange.objects.create(service="ai")
        event = record_event("person.recorded", actor=user, metadata={"person_id": person.pk})
        AuditEventNetwork.objects.create(event=event, ip_address=REAL["ip"])
        session = SessionStore()
        session["note"] = REAL["email"]
        session.create()
    return {
        "lots": (lot1, lot2),
        "person": person,
        "other": other,
        "user": user,
        "audit_count": AuditEvent.objects.count(),
    }


# --- Classification -----------------------------------------------------------------------


def test_every_text_field_is_classified_and_nothing_is_stale():
    assert maskcopy.unclassified() == []
    assert maskcopy.stale_entries() == []


def test_a_new_unclassified_field_fails_and_stops_the_masker(monkeypatch):
    monkeypatch.delitem(F.FIELDS["community.Person"], "email")
    missing = maskcopy.unclassified()
    assert "community.Person.email" in missing
    assert "community.HistoricalPerson.email" in missing  # history follows its model
    with pytest.raises(maskcopy.MaskError, match="not classified"):
        maskcopy.mask("default")


def test_every_dropped_table_is_emptied_in_order():
    assert set(F.DROP_ORDER) == F.DROPPED


# --- The masked copy ----------------------------------------------------------------------


def test_no_seeded_real_value_survives_anywhere(production):
    before = _all_text()
    for value in REAL.values():
        assert value.split("\n")[0] in before  # the seed really holds them
    report = maskcopy.mask("default")
    after = _all_text()
    for key, value in REAL.items():
        for part in value.split("\n"):
            assert part not in after, key
    assert "Realperson" not in after and "Quillfeather" not in after
    assert "Wintergreen" not in after
    assert report.residual == []
    assert report.dropped["mfa.Authenticator"] >= 1
    assert report.dropped["sessions.Session"] >= 1


def test_board_written_faq_and_event_titles_are_masked(production):
    """CodeRabbit sweep (scoping): an outside contact's name written only
    in an FAQ answer or an event title is masked like any other text."""
    from comms.models import Event, FaqEntry

    name2 = REAL["name2"]
    with system_access("test seed"):
        FaqEntry.objects.create(
            question=f"Who mows? {name2}",
            answer=f"Call {name2} about the lawn.",
            category=f"{name2} topics",
            updated_by=production["user"],
        )
        Event.objects.create(
            title=f"Walk with {name2}",
            starts_at=datetime.datetime(2026, 5, 1, 10, tzinfo=datetime.UTC),
            created_by=production["user"],
        )
    report = maskcopy.mask("default")
    after = _all_text()
    assert name2 not in after
    assert "about the lawn" not in after  # typed text becomes placeholder text
    assert report.residual == []


def test_people_map_consistently_within_a_copy(production):
    from arc.models import SignoffRequest
    from operations.models import Vendor

    maskcopy.mask("default")
    with system_access("test"):
        person = Person.objects.get(pk=production["person"].pk)
        other = Person.objects.get(pk=production["other"].pk)
        user = person.user
        signoff = SignoffRequest.objects.get()
        vendor = Vendor.objects.get()
        lot1, lot2 = (Lot.objects.get(pk=lot.pk) for lot in production["lots"])
        profile = ContactProfile.objects.get(person=person)
    assert person.email == user.email and person.email.endswith("@example.invalid")
    assert person.email.startswith("person-")
    assert signoff.name == other.display_name == vendor.contact_name
    assert signoff.email == other.email == vendor.email
    assert profile.phone == vendor.phone and f"-{maskcopy.FICTIONAL_EXCHANGE}-01" in profile.phone
    # The homes keep their numbers; their street is one fictional street.
    assert (lot1.number, lot2.number) == (12, 14)
    assert lot1.street_address.startswith("12 ") and lot2.street_address.startswith("14 ")
    assert lot1.street_address[3:] == lot2.street_address[3:]
    assert signoff.address == lot2.street_address
    assert profile.mail_street == "77 " + lot1.street_address[3:]
    assert "Test" in lot1.street_address


def _masked_names(salt: bytes) -> tuple[str, str]:
    with transaction.atomic():
        maskcopy.mask("default", salt=salt)
        with system_access("test"):
            names = tuple(Person.objects.order_by("pk").values_list("display_name", flat=True))
        transaction.set_rollback(True)
    return names


def test_the_same_salt_gives_the_same_copy_and_another_salt_another(production):
    with system_access("test"):
        for i in range(30):
            PersonFactory(display_name=f"Extra Neighbor {i}", email=f"extra{i}@example.org")
    a = _masked_names(b"a" * 32)
    assert a == _masked_names(b"a" * 32)
    b = _masked_names(b"b" * 32)
    assert a != b
    assert set(a).isdisjoint({REAL["name"], REAL["name2"]})


def test_amounts_counts_states_and_audit_structure_are_kept(production):
    from audit.models import AuditEvent
    from compliance.models import Violation
    from ledger.models import LedgerEntry

    with system_access("test"):
        amounts = sorted(LedgerEntry.objects.values_list("amount_cents", flat=True))
        states = list(Violation.objects.values_list("state", flat=True))
    maskcopy.mask("default")
    with system_access("test"):
        assert sorted(LedgerEntry.objects.values_list("amount_cents", flat=True)) == amounts
        assert list(Violation.objects.values_list("state", flat=True)) == states
        entry = LedgerEntry.objects.first()
    assert AuditEvent.objects.count() == production["audit_count"]
    assert REAL["name"] not in entry.description and entry.description


def test_files_become_placeholders_of_the_same_type(production):
    from PIL import Image

    from documents.models import Attachment

    report = maskcopy.mask("default")
    assert report.files >= 1
    with system_access("test"):
        att = Attachment.objects.get()
    assert att.file.name == f"test-copy/documents_attachment/{att.pk}.jpg"
    assert att.original_filename == f"placeholder-{att.pk}.jpg"
    data = maskcopy.placeholder_bytes(".jpg")
    assert att.sha256 == hashlib.sha256(data).hexdigest() and att.size == len(data)
    storage = InMemoryStorage()
    assert maskcopy.write_placeholders(storage) >= 1
    with storage.open(att.file.name) as f:
        Image.open(io.BytesIO(f.read())).load()


def test_append_only_rows_are_rewritten_only_here_and_their_guards_come_back(production):
    from audit.models import AuditEvent
    from core.append_only import AppendOnlyError
    from ledger.models import LedgerEntry

    maskcopy.mask("default")
    with connection.cursor() as c:
        c.execute(
            "SELECT count(*) FROM pg_trigger WHERE tgrelid = 'ledger_ledgerentry'::regclass "
            "AND NOT tgisinternal AND tgenabled = 'D'"
        )
        assert c.fetchone()[0] == 0
    with system_access("test"), pytest.raises(AppendOnlyError):
        LedgerEntry.objects.update(description="x")
    from django.db import DatabaseError

    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as c:
        c.execute("UPDATE audit_auditevent SET action = 'x'")
    assert AuditEvent.objects.exists()


def test_secret_ballots_are_untouched_and_the_sealed_pool_is_dropped(settings):
    from community import services as community
    from governance import mixing, services
    from governance.models import Ballot, PendingSecretChoice, SecretChoice, VoteKind
    from governance.tests.helpers import close_early, window_kw

    settings.SECRET_BALLOT_MIX_MIN = 2
    board = make_member(board=True)
    community.set_rule(key="vote.quorum_percent", value="10", citation="Bylaws (test)", actor=board)
    community.set_rule(key="vote.pass_percent", value="50", citation="Decl. (test)", actor=board)

    def secret_vote(title):
        vote = services.create_vote(
            title=title, kind=VoteKind.FORMAL, options=["Yes", "No"], secret=True, actor=board
        )
        return services.open_vote(vote, actor=board, **window_kw())

    closed, still_open = secret_vote("Fountain?"), secret_vote("Benches?")
    for i in range(4):
        lot = LotFactory()
        voter = make_member(lots=[lot])
        for vote in (closed, still_open):
            option = vote.options.order_by("position")[i % 2]
            services.cast_ballot(vote, option_id=option.pk, lot_id=lot.pk, actor=voter)
    mixing.flush("vote", closed.pk)
    close_early(closed, board)

    def snapshot():
        with connection.cursor() as c:
            c.execute("SELECT * FROM governance_secretchoice ORDER BY id")
            choices = c.fetchall()
            c.execute("SELECT * FROM governance_ballot ORDER BY id")
            ballots = c.fetchall()
        return choices, ballots

    with system_access("test"):
        assert PendingSecretChoice.objects.filter(vote=still_open).exists()
    choices, ballots = snapshot()
    assert len(choices) == 4 and Ballot.objects.unscoped("test").filter(vote=closed).count() == 4
    maskcopy.mask("default")
    assert snapshot() == (choices, ballots)
    with system_access("test"):
        assert not PendingSecretChoice.objects.exists()
    # The permanent choices still hold nothing that names a person or a home.
    columns = {f.name for f in SecretChoice._meta.concrete_fields}
    assert not columns & {"person", "lot", "cast_by", "ballot", "created_at"}


# --- Refusals -----------------------------------------------------------------------------


def test_the_live_database_and_odd_names_are_refused(settings):
    settings.LIVE_DATABASE_NAME = connection.settings_dict["NAME"]
    with pytest.raises(maskcopy.MaskError, match="live database"):
        maskcopy.mask("default")
    with pytest.raises(maskcopy.MaskError, match="hoa_maskcopy_"), maskcopy.copy_database("hoa"):
        pass


def test_a_real_value_left_in_a_kept_column_refuses_the_copy(production, monkeypatch):
    monkeypatch.setitem(F.FIELDS["community.ContactProfile"], "phone", F.KEEP)
    with pytest.raises(maskcopy.MaskError) as exc:
        maskcopy.mask("default")
    assert "community_contactprofile.phone" in str(exc.value)
    assert REAL["phone"] not in str(exc.value)
    # Nothing was changed: the transaction rolled back.
    with system_access("test"):
        assert Person.objects.filter(display_name=REAL["name"]).exists()


def test_open_tasks_carried_in_the_copy_never_run(production):
    from core.models import HostTask

    task = HostTask.objects.create(kind="backup", requested_by=production["user"])
    maskcopy.mask("default")
    task.refresh_from_db()
    assert task.state == "refused" and "masked test copy" in task.summary
    assert timezone.now() - task.finished_at < datetime.timedelta(minutes=5)


def test_changes_waiting_out_their_notice_are_canceled_in_the_copy(production):
    """Their value is masked too: taking effect there would fail, or set nonsense."""
    from core import approval_rules, delayed
    from core.models import DelayedAction, DelayedActionEvent

    def waiting():
        return DelayedAction.objects.create(
            kind=approval_rules.LOOSEN_KIND,
            payload={"changes": [{"key": "x", "setting": "threshold", "value": "250000"}]},
            summary="Change a rule",
            delay_hours=0,
        )

    done, action = waiting(), waiting()
    DelayedActionEvent.objects.create(action=done, kind="applied")
    maskcopy.mask("default")
    assert [e.kind for e in action.events.all()] == ["cancelled"]
    assert [e.kind for e in done.events.all()] == ["applied"]
    delayed.apply_due()
    assert action.events.count() == 1


# --- Added for 0.55.0: the verification step, the live database, keys and balances ------


def test_the_classification_names_no_model_twice():
    """A model listed twice in the dict literal silently loses the first
    entry's fields; the completeness test would then miss a field."""
    import ast
    from pathlib import Path

    tree = ast.parse(Path(F.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            keys = [k.value for k in node.keys if isinstance(k, ast.Constant)]
            assert len(keys) == len(set(keys)), sorted(k for k in keys if keys.count(k) > 1)


def test_balances_relationships_and_logins_after_masking(production):
    from core.models import CredentialChange, CredentialReseal, CredentialValue
    from ledger import services as ledger

    lot1, lot2 = production["lots"]
    before = (ledger.balance(lot1.pk), ledger.balance(lot2.pk))
    assert before[0] == 25000 + 1234 + 2500
    assert CredentialChange.objects.exists()
    maskcopy.mask("default")
    assert (ledger.balance(lot1.pk), ledger.balance(lot2.pk)) == before
    # Keys are never copied: every Keys-and-connections table is empty.
    assert not CredentialChange.objects.exists()
    assert not CredentialValue.objects.exists() and not CredentialReseal.objects.exists()
    from arc.models import ArcRequest

    with system_access("test"):
        person = Person.objects.select_related("user").get(pk=production["person"].pk)
        arc = ArcRequest.objects.get()
    # The login still belongs to the same person, and cannot sign in; the
    # ARC request is still theirs, for the same home.
    assert person.user_id == production["user"].pk
    assert not person.user.has_usable_password()
    assert (arc.applicant_id, arc.lot_id) == (person.pk, lot1.pk)


def test_a_connection_to_the_portals_own_database_is_refused():
    """Never the live database: an alias that points at the database the
    portal itself uses (same name, host and port) is refused, whatever its
    alias is called."""
    from django.db import connections

    conf = dict(connections.settings["default"])
    connections.settings["maskcopy_same"] = conf
    try:
        with pytest.raises(maskcopy.MaskError, match="live database"):
            maskcopy.check_target("maskcopy_same")
    finally:
        connections.settings.pop("maskcopy_same", None)


def test_the_verification_catches_a_planted_email_and_phone(production):
    """Something real in a column marked as kept (say, an address pasted
    into a task summary) is found by its pattern even though the masker
    never saw it as a person's value; the copy is refused, naming the
    column and never the value."""
    from core.models import HostTask

    HostTask.objects.create(
        kind="backup",
        requested_by=production["user"],
        state="succeeded",
        summary="Sent to planted.leak@realmail.example.org",
        output_tail="Call (610) 555-0109 if it fails",
    )
    with pytest.raises(maskcopy.MaskError) as exc:
        maskcopy.mask("default")
    message = str(exc.value)
    assert "core_hosttask.summary (email)" in message
    assert "core_hosttask.output_tail (phone)" in message
    assert "planted.leak" not in message and "867" not in message


def test_the_verification_passes_a_clean_copy_and_fails_a_later_leak(production):
    from core.models import HostTask

    maskcopy.mask("default")
    assert maskcopy.verify("default") == []
    HostTask.objects.create(
        kind="backup", requested_by=production["user"], state="succeeded", summary="ok"
    )
    HostTask.objects.filter(summary="ok").update(summary="owner 215.555.0142 called")
    assert maskcopy.verify("default") == ["core_hosttask.summary (phone)"]
    # Fictional values pass: 555 numbers and example.invalid addresses.
    HostTask.objects.filter(summary__startswith="owner").update(
        summary=f"person-3@example.invalid, 610-{maskcopy.FICTIONAL_EXCHANGE}-0103"
    )
    assert maskcopy.verify("default") == []


def test_the_verification_checks_the_original_names_too(production):
    maskcopy.mask("default")
    with system_access("test"):
        Person.objects.filter(pk=production["other"].pk).update(display_name=REAL["name2"])
    found = maskcopy.verify("default", originals={REAL["name2"]})
    assert "community_person.display_name" in found


def test_the_welcome_letter_wording_becomes_the_default_wording(production):
    # EXP-005 (0.56.0 review): the board's wording is free text that may sign off
    # with a board member's name; the copy carries the portal's default wording.
    from community import welcome_letter
    from community.models import WelcomeLetterVersion

    assert F.FIELDS["community.WelcomeLetterVersion"] == {
        "kind": F.K,
        "subject": F.DEFAULT,
        "body": F.DEFAULT,
    }
    with system_access("test seed"):
        for n in (1, 2):
            WelcomeLetterVersion.objects.create(
                subject=f"Welcome from {REAL['name']} ({n})",
                body=f"Dear {{owner_names}},\n\nCall {REAL['name2']} at {REAL['phone']}.\n",
                saved_by=production["user"],
            )
    maskcopy.mask("default")
    with system_access("test"):
        rows = list(WelcomeLetterVersion.objects.values_list("subject", "body", "saved_by_id"))
    assert len(rows) == 2
    for subject, body, saved_by in rows:
        assert subject == welcome_letter.DEFAULT_SUBJECT
        assert body == welcome_letter.DEFAULT_BODY
        assert saved_by == production["user"].pk  # the history's shape is kept
    text = _all_text()
    assert REAL["name"] not in text and REAL["name2"] not in text


def test_a_default_field_needs_its_default_wording(monkeypatch):
    monkeypatch.setattr(F, "DEFAULT_VALUES", {})
    assert "community.WelcomeLetterVersion.body (no default wording)" in maskcopy.unclassified()


def test_a_masked_copy_still_knows_an_opening_balance():
    """Catch-up #440 (SIR-504): "opening:<id>" keeps the portal's own word, and a person's
    word before a colon never does."""
    masker = maskcopy._Masker("default", b"s" * 32)
    kept = masker._ref("opening:42")
    assert kept.startswith("opening:masked") and "42" not in kept[:14]
    assert masker._ref("Morgan: 42").startswith("masked")


def test_a_board_letters_fingerprint_matches_its_masked_words(production):
    """Catch-up #443: an agreement in the copy is still about the words beside it."""
    import hashlib

    from community.tests.factories import make_member
    from documents import board_letters
    from documents.models import BoardLetterVersion

    letter = board_letters.create(
        actor=make_member(board=True),
        recipient_name=REAL["name"],
        recipient_address=f"14 {REAL['street']}\nAnytown, PA 19000",
        subject="Notice",
        salutation="Hello:",
        body=REAL["violation"],
        closing="Sincerely,",
        certified_note=True,
        signers=["board"],
    )
    with system_access("test"):
        before = BoardLetterVersion.objects.get(letter=letter).sha256
    maskcopy.mask("default")
    with system_access("test"):
        version = BoardLetterVersion.objects.get(letter=letter)
    words = board_letters.canonical(version)
    assert REAL["name"] not in words and version.sha256 != before
    assert version.sha256 == hashlib.sha256(words.encode()).hexdigest()


def test_board_letters_are_read_from_the_copy_never_the_live_database():
    from django.utils.connection import ConnectionDoesNotExist

    masker = maskcopy._Masker("default", b"s" * 32)
    masker.alias = "no-such-copy"
    with pytest.raises(ConnectionDoesNotExist):
        masker.reseal_board_letters()


def test_attachments_of_one_person_with_names_of_one_length_are_masked(production):
    """D-MAIL-ATTACH: they differ in the file or only in the name, and still do in the copy."""
    from community.tests.factories import make_member
    from documents.models import MailAttachment

    by = make_member(board=True)
    for title, sha in (
        ("Pool rules", "a" * 64),
        ("Fence form", "b" * 64),
        ("Fence rule", "a" * 64),  # the first file again, under another name
    ):
        MailAttachment.objects.create(title=title, sha256=sha, pages=1, uploaded_by=by)
    maskcopy.mask("default")
    rows = MailAttachment.objects.values_list("title", "sha256")
    assert len(set(rows)) == 3 and len({s for _, s in rows}) == 2
    assert not {"Pool rules", "Fence form", "Fence rule"} & {t for t, _ in rows}
    assert not {"a" * 64, "b" * 64} & {s for _, s in rows}
