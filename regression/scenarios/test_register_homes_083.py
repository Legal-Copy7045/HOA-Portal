"""0.83.0 as the personas: the homes and owners register (homes without owners,
blank addresses, joint-owner rows, email fill-in with a fresh check, conflicts
keeping the portal's by default, the download), the board's "Email on record"
box, homes without owners (D175: no dues, not counted, first-owner proration),
the Setup guide's seven sections and the renamed labels.

The virus scan of an uploaded register is the module's test seam
(``register_import.scan``, as community/tests/test_register_*.py use): no
scanner runs in tests. Fresh second-factor checks come from the session the
persona signed in with (password, then the authenticator code), never from
switching the check off.
"""

import calendar
import csv
import datetime
import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

HEADER = "lot,street_address,owner_name,owner_email,owner_since,ownership_type"
NOT_BOARD = ["manager", "auditor", "sysadmin", "sole_owner", "authorized", "tenant"]


@pytest.fixture(autouse=True)
def _clean_scan(monkeypatch):
    from community import register_import as ri
    from documents.models import ScanResult

    monkeypatch.setattr(ri, "scan", lambda f: (ScanResult.CLEAN, "test"))


def _upload(client, *rows, raw: bytes | None = None, name="register.csv"):
    from community.models import RegisterImport

    data = raw if raw is not None else (HEADER + "\n" + "\n".join(rows) + "\n").encode()
    client.post(
        reverse("register_import"),
        {"file": SimpleUploadedFile(name, data, content_type="text/csv")},
    )
    return RegisterImport.objects.latest("id")


def _check(client, record):
    return client.get(reverse("register_import_detail", args=[record.pk]))


def _import(client, record, choices=None, follow=True):
    expect = _check(client, record).context["fingerprint"]
    return client.post(
        reverse("register_import_run", args=[record.pk]),
        {"expect": expect, **(choices or {})},
        follow=follow,
    )


def _lot(number):
    from community.models import Lot
    from core.scoping import system_access

    with system_access("persona register"):
        return Lot.objects.filter(number=number).first()


def _owners(number):
    from community.models import Ownership
    from core.scoping import system_access

    with system_access("persona register"):
        return dict(
            Ownership.objects.active()
            .filter(lot__number=number)
            .values_list("person__display_name", "person__email")
        )


def _email(person):
    from community.models import Person
    from core.scoping import system_access

    with system_access("persona register"):
        return Person.objects.get(pk=person.pk).email


def _owner_without_email(lot, name):
    """A current owner the first import recorded without an email (no login)."""
    from community import services
    from community.models import Person
    from core.policy import SYSTEM
    from core.scoping import system_access

    with system_access("persona register"):
        person = Person.objects.create(display_name=name, email="")
    services.record_ownership(
        person=person,
        lot=lot,
        start_date=timezone.localdate() - datetime.timedelta(days=500),
        actor=SYSTEM,
    )
    return person


# --- register.import ------------------------------------------------------------------------


@pytest.mark.scenario("register.import")
@pytest.mark.parametrize("who", ["president", "treasurer"])
def test_the_board_loads_homes_without_owners_and_a_lot_still_being_built(world, as_, effects, who):
    client = as_(who)
    record = _upload(client, "901,901 Example Court,,,,", "902,,,,,")
    page = _check(client, record)
    assert [str(p) for p in page.context["result"].problems] == []
    assert page.context["counts"]["homes_without_owners"] == 2
    assert b"Lot 902 (no address yet)" in page.content
    _import(client, record)
    assert _lot(901).street_address == "901 Example Court" and _owners(901) == {}
    assert not _lot(902).has_address and _owners(902) == {}
    imported = effects.audit("register.imported")
    assert imported and imported[-1].actor_id == world.user(who).pk
    assert "@" not in str(imported[-1].metadata)


@pytest.mark.scenario("register.import", persona="secretary")
def test_joint_owner_rows_are_forgiving(world, as_, effects):
    """A shared email goes to the first owner listed, Lane/Ln is one address,
    a repeated row is skipped with a note; nothing personal in the audit."""
    client = as_("secretary")
    record = _upload(
        client,
        "903,903 Example Lane,Pat Fictional,family903@example.com,2019-06-14,joint",
        "903,903 Example Ln,Sam Fictional,family903@example.com,2019-06-14,joint",
        "903,903 Example Lane,Pat Fictional,family903@example.com,2019-06-14,joint",
    )
    page = _check(client, record)
    notes = [str(n) for n in page.context["result"].notes]
    assert [str(p) for p in page.context["result"].problems] == []
    assert any("share one email; it was given to Pat Fictional" in n for n in notes), notes
    assert any("repeats row" in n and "skipped" in n for n in notes), notes
    _import(client, record)
    assert _owners(903) == {"Pat Fictional": "family903@example.com", "Sam Fictional": ""}
    assert _lot(903).street_address == "903 Example Lane"
    for event in effects.audit():
        if event.action.startswith("register."):
            assert "@" not in str(event.metadata) and "Fictional" not in str(event.metadata)


@pytest.mark.scenario("register.import")
@pytest.mark.parametrize("who", NOT_BOARD)
def test_nobody_off_the_board_imports_the_register(world, as_, who):
    from community.models import RegisterImport

    client = as_(who)
    before = RegisterImport.objects.count()
    assert client.get(reverse("register_import")).status_code in (403, 404)
    response = client.post(
        reverse("register_import"),
        {"file": SimpleUploadedFile("r.csv", f"{HEADER}\n904,904 X Court,,,,\n".encode())},
    )
    assert response.status_code in (403, 404)
    assert RegisterImport.objects.count() == before and _lot(904) is None


# --- register.reupload ----------------------------------------------------------------------


@pytest.mark.scenario("register.reupload", persona="president")
def test_the_signed_in_session_counts_as_a_fresh_check(world, as_):
    """The persona's own sign-in recorded the authenticator code's use: the
    fresh-check window the email fill-in needs comes from that, as in life."""
    methods = as_("president").session.get("account_authentication_methods") or []
    assert any(m.get("method") == "mfa" for m in methods), methods


@pytest.mark.scenario("register.reupload")
@pytest.mark.parametrize("who", ["president"])
def test_a_reupload_fills_in_missing_emails_but_not_on_the_importers_own_home(
    world, as_, effects, who
):
    """President's home gains a co-owner with no email; another home has an
    owner with none. The president's upload fills the other home's email and
    leaves their own household's for another board member, who then fills it."""
    mine = _owner_without_email(world[who].lot, "Lee Fictional")
    theirs_lot = world.lots["paper_owner"]
    theirs = _owner_without_email(theirs_lot, "Kim Fictional")
    rows = (
        f"{world[who].lot.number},{world[who].lot.street_address},"
        f"{world[who].person.display_name},{world[who].person.email},2019-06-14,joint",
        f"{world[who].lot.number},{world[who].lot.street_address},Lee Fictional,"
        "lee.fictional@example.com,2019-06-14,joint",
        f"{theirs_lot.number},{theirs_lot.street_address},"
        f"{world['paper_owner'].person.display_name},{world['paper_owner'].email},2019-06-14,joint",
        f"{theirs_lot.number},{theirs_lot.street_address},Kim Fictional,"
        "kim.fictional@example.com,2019-06-14,joint",
    )
    client = as_(who)
    record = _upload(client, *rows)
    page = _check(client, record)
    assert [e["person_id"] for e in page.context["result"].emails] == [theirs.pk]
    assert b"its emails are left for another board member" in page.content
    _import(client, record)
    assert _email(theirs) == "kim.fictional@example.com"
    assert _email(mine) == ""
    filled = effects.audit("register.emails_filled")
    assert filled and "@" not in str(filled[-1].metadata)
    refused = effects.audit("policy.own_matter_refused")
    assert refused and refused[-1].metadata["area"] == "register"
    # Another board member's upload fills it.
    other = as_("treasurer")
    _import(other, _upload(other, *rows))
    assert _email(mine) == "lee.fictional@example.com"


@pytest.mark.scenario("register.reupload", persona="secretary")
def test_the_download_reads_back_with_nothing_to_change(world, as_, effects):
    """The persona community exported and uploaded again unedited: same
    format, nothing to change, nothing written (every household shape)."""
    from community.models import Lot, Ownership, Person
    from core.scoping import system_access

    client = as_("secretary")
    response = client.get(reverse("register_export", args=["csv"]))
    assert response.status_code == 200
    assert response["Content-Disposition"].startswith('attachment; filename="register-')
    exported = effects.audit("register.exported")
    assert exported and "@" not in str(exported[-1].metadata)
    rows = list(csv.reader(io.StringIO(response.content.decode())))
    names = {r[2] for r in rows[1:]}
    for key in ("joint_a", "joint_b", "mixed_sole", "mixed_joint", "two_lots", "sole_no_login"):
        assert world[key].person.display_name in names, key
    assert world["former_owner"].person.display_name not in names
    with system_access("persona register"):
        before = (Lot.objects.count(), Person.objects.count(), Ownership.objects.count())
    record = _upload(client, raw=response.content)
    page = _check(client, record)
    result = page.context["result"]
    assert result.ok, [str(p) for p in result.problems]
    assert [(c.field, c.message) for c in result.conflicts] == [] and result.emails == [], (
        "an unedited download does not read back as unchanged"
    )
    assert page.context["nothing_to_do"]
    with system_access("persona register"):
        after = (Lot.objects.count(), Person.objects.count(), Ownership.objects.count())
    assert before == after


@pytest.mark.scenario("register.reupload", persona="treasurer")
def test_a_difference_keeps_the_portals_by_default_and_owners_never_change(world, as_):
    client = as_("treasurer")
    body = client.get(reverse("register_export", args=["csv"])).content.decode()
    rows = list(csv.reader(io.StringIO(body)))
    sole = world.lots["sole_owner"]
    for row in rows[1:]:
        if row[0] == str(sole.number):
            row[1] = sole.street_address + " East"
        if row[0] == str(world.lots["two_lots_2"].number):
            row[2] = "Somebody Else Fictional"  # a change of owners
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    record = _upload(client, raw=out.getvalue().encode())
    page = _check(client, record)
    html = page.content.decode()
    address = [c for c in page.context["result"].conflicts if c.field == "street_address"]
    owners = [c for c in page.context["result"].conflicts if c.field == "owners"]
    assert len(address) == 1 and len(owners) == 1
    assert f'name="choice-{address[0].key}" value="keep" checked' in html
    assert not owners[0].choice and 'data-testid="conflict-transfer"' in html
    _import(client, record, {f"choice-{owners[0].key}": "file"})
    assert _lot(sole.number).street_address == sole.street_address
    assert set(_owners(world.lots["two_lots_2"].number)) == {world["two_lots"].person.display_name}


@pytest.mark.scenario("register.reupload")
@pytest.mark.parametrize("who", NOT_BOARD)
def test_nobody_off_the_board_downloads_the_register(world, as_, effects, who):
    for fmt in ("csv", "xlsx"):
        response = as_(who).get(reverse("register_export", args=[fmt]))
        assert response.status_code in (403, 404), (who, fmt)
        assert world["sole_owner"].email.encode() not in response.content
    assert not effects.audit("register.exported")


# --- person.email_on_record -------------------------------------------------------------------


def _post_email(client, person, email):
    return client.post(reverse("person_email", args=[person.pk]), {"email": email})


@pytest.mark.scenario("person.email_on_record")
@pytest.mark.parametrize("who", ["president", "secretary"])
def test_the_board_sets_a_not_signed_up_owners_email_and_old_links_stop(world, as_, effects, who):
    from accounts import services as account_services
    from accounts.models import Invitation
    from core.policy import SYSTEM
    from core.scoping import system_access

    target = world["paper_no_login"].person
    invitation = account_services.create_invitation(person=target, actor=SYSTEM, send_email=False)
    with system_access("persona invitation"):
        Invitation.objects.filter(pk=invitation.pk).update(
            token_hash=account_services.token_hash("persona-old-link")
        )
    assert account_services.find_open_invitation("persona-old-link") is not None
    client = as_(who)
    page = client.get(reverse("person_detail", args=[target.pk]))
    assert b'data-testid="person-email-save"' in page.content
    response = _post_email(client, target, "paper.new@persona.example.com")
    assert response.status_code == 302
    assert _email(target) == "paper.new@persona.example.com"
    assert account_services.find_open_invitation("persona-old-link") is None
    event = effects.audit("person.email_set_by_board")
    assert event and event[-1].metadata == {
        "person_id": target.pk,
        "replaced": True,
        "invitations_cancelled": 1,
        "email_choice_reset": False,
    }
    assert event[-1].actor_id == world.user(who).pk
    assert effects.audit("invite.revoked")


@pytest.mark.scenario("person.email_on_record")
@pytest.mark.parametrize("who", NOT_BOARD)
def test_nobody_off_the_board_sets_an_email_on_record(world, as_, who):
    target = world["paper_no_login"].person
    before = _email(target)
    response = _post_email(as_(who), target, "elsewhere@persona.example.com")
    assert response.status_code in (403, 404), who
    assert _email(target) == before


@pytest.mark.scenario("person.email_on_record", persona="director")
def test_a_board_member_never_sets_their_own_households_email(world, as_, effects):
    """The director joined the home of the sole owner without a login: that
    co-owner's email is left for another board member (D65)."""
    target = world["sole_no_login"].person
    before = _email(target)
    _post_email(as_("director"), target, "co.owner@persona.example.com")
    assert _email(target) == before
    refused = effects.audit("policy.own_matter_refused")
    assert refused and refused[-1].metadata["area"] == "person"
    _post_email(as_("president"), target, "co.owner@persona.example.com")
    assert _email(target) == "co.owner@persona.example.com"


@pytest.mark.scenario("person.email_on_record", persona="president")
def test_once_signed_up_the_email_is_the_persons_own(world, as_):
    target = world["sole_owner"].person
    page = as_("president").get(reverse("person_detail", args=[target.pk]))
    # The board can only help someone who lost the mailbox (D-SIGNIN-EMAIL), never the manager.
    assert b'data-testid="person-email-save"' not in page.content
    assert b'data-testid="person-signin-email-save"' in page.content
    _post_email(as_("manager"), target, "redirected@persona.example.com")
    assert _email(target) == world["sole_owner"].email


# --- homes.ownerless (D175) -------------------------------------------------------------------


def _next_month():
    today = timezone.localdate()
    return (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)


def _charges(lot, kind="assessment"):
    from core.scoping import system_access
    from ledger.models import LedgerEntry

    with system_access("persona charges"):
        return list(LedgerEntry.objects.filter(lot=lot, kind=kind).order_by("posted_on", "id"))


def _empty_home(number=905):
    from community.models import Lot

    return Lot.objects.create(number=number, street_address=f"{number} Unbuilt Court (fictional)")


@pytest.mark.scenario("homes.ownerless", persona="treasurer")
def test_a_home_without_an_owner_owes_no_dues(world, effects):
    from ledger import services as ledger

    empty = _empty_home()
    today = timezone.localdate()
    ledger.post_monthly_assessments(
        year=today.year, month=today.month, actor=world.user("treasurer")
    )
    assert _charges(empty) == []
    for name in ("sole_owner", "two_lots_1", "two_lots_2", "demo_join"):
        assert any(c.period == f"{today:%Y-%m}" for c in _charges(world.lots[name])), name
    posted = effects.audit("ledger.assessments_posted")
    assert posted and posted[-1].metadata["without_owner"] == 1


@pytest.mark.scenario("homes.ownerless", persona="president")
def test_a_home_without_an_owner_is_not_counted_for_quorum(world):
    from governance import services as governance

    _empty_home()
    president = world.user("president")
    vote = governance.create_vote(
        title="Pave the path (persona)", kind="formal", options=["Yes", "No"], actor=president
    )
    vote = governance.open_vote(
        vote,
        opens_at=timezone.now(),
        closes_at=timezone.now() + datetime.timedelta(days=30),
        actor=president,
    )
    assert (vote.eligible_lots, vote.homes_not_counted) == (len(world.lots), 1)


@pytest.mark.scenario("homes.ownerless", persona="president")
def test_a_first_owner_pays_the_first_month_by_the_day(world):
    """A new home's first owner from the 10th of next month: that month's
    charge is by the day; the next month is whole."""
    from community import services
    from community.models import Person
    from core.scoping import system_access
    from ledger import services as ledger

    empty = _empty_home()
    year, month = _next_month()
    days = calendar.monthrange(year, month)[1]
    with system_access("persona first owner"):
        buyer = Person.objects.create(display_name="First Owner Fictional")
    services.record_ownership(
        person=buyer,
        lot=empty,
        start_date=datetime.date(year, month, 10),
        actor=world.user("president"),
    )
    ledger.post_monthly_assessments(year=year, month=month, actor=world.user("treasurer"))
    (charge,) = _charges(empty)
    want = ledger.prorated_cents(P.MONTHLY_CENTS, datetime.date(year, month, 10))
    assert charge.amount_cents == want[0] < P.MONTHLY_CENTS
    assert charge.description.endswith(f"(Prorated: {days - 9} of {days} days)")


@pytest.mark.scenario("homes.ownerless")
@pytest.mark.parametrize("who", ["buyer", "sole_owner", "joint_a", "mixed_sole", "director"])
def test_sales_co_owners_and_old_deeds_pay_whole_months(world, who):
    """The buyer bought 30 days ago (a sale: whole months), the director joined
    a home as co-owner today (never prorated), everyone else's deed predates the
    portal's first charges (charged normally)."""
    from ledger import services as ledger

    year, month = _next_month()
    ledger.post_monthly_assessments(year=year, month=month, actor=world.user("treasurer"))
    for lot in world[who].lots:
        charges = _charges(lot)
        assert charges, (who, lot)
        assert all("Prorated" not in c.description for c in charges), (who, lot)
        assert all(c.amount_cents == P.MONTHLY_CENTS for c in charges), (who, lot)


# --- setup.sections ---------------------------------------------------------------------------

SECTIONS = [
    "Your community",
    "People and sign-in",
    "Email and notices",
    "Money: charges and payments",
    "Money: books and planning",
    "Running the community",
    "Server extras (for the sysadmin)",
]


@pytest.mark.scenario("setup.sections")
@pytest.mark.parametrize("who", P.BOARD)
def test_the_setup_guide_runs_in_seven_sections_with_the_homes_step(world, as_, who):
    from community import setup

    client = as_(who)
    hub = client.get(reverse("settings_hub")).content.decode()
    # B5 (0.104.0): the seven needed steps come first, open, as their own section;
    # the seven topical sections fold under "Review when ready".
    required, rest = hub.split('data-testid="setup-all-steps"', 1)
    required = required.split('data-testid="setup-required-path"', 1)[1]
    assert "Needed before opening" in required
    assert required.count('data-testid="setup-step-item"') == 7
    steps = rest.split("</details>", 1)[0]
    positions = [steps.find(title.replace("&", "&amp;")) for title in SECTIONS]
    assert all(p >= 0 for p in positions), dict(zip(SECTIONS, positions, strict=True))
    assert positions == sorted(positions), "sections out of order"
    assert 'data-testid="setup-needed-tag"' not in steps
    assert "Optional, later" not in hub
    homes = client.get(reverse("setup_step", args=["homes"]))
    assert homes.status_code == 200
    page = homes.content.decode()
    assert "Homes and owners" in page and setup.NEEDED_TAG in page
    assert reverse("register_import") in page


@pytest.mark.scenario("setup.sections")
@pytest.mark.parametrize("who", NOT_BOARD)
def test_the_setup_guide_is_the_boards(world, as_, effects, who):
    client = as_(who)
    effects.mark()
    for url in (reverse("setup_home"), reverse("setup_step", args=["homes"])):
        response = client.get(url)
        assert response.status_code in (403, 404), (who, url)
        assert "Needed before opening" not in response.content.decode()
    assert effects.nothing_changed(), effects.changes()


# --- names.renamed ----------------------------------------------------------------------------

OLD_CONTACT = ("Authorized contact", "authorized contact")
OLD_LETTER = (
    "President's letter",
    "President" + chr(0x2019) + "s letter",
    "President&#x27;s letter",
)


@pytest.mark.scenario("names.renamed")
@pytest.mark.parametrize("who", ["joint_a", "joint_b", "president"])
def test_household_members_are_called_household_members(world, as_, who):
    client = as_(who)
    if who == "president":
        url = reverse("lot_detail", args=[world.lots["joint"].pk])
    else:
        url = reverse("my_lot")
    page = client.get(url)
    assert page.status_code == 200
    text = page.content.decode()
    name = world["authorized"].person.display_name
    assert name in text
    # The persona's own name says "Authorized contact" (personas.py labels): leave it out.
    text = text.replace(name, "")
    assert "Household member" in text
    assert not any(old in text for old in OLD_CONTACT), who


@pytest.mark.scenario("names.renamed")
@pytest.mark.parametrize("who", ["president", "secretary"])
def test_the_presidents_letter_is_the_annual_board_letter(world, as_, who):
    page = as_(who).get(reverse("presidents_letters"))
    assert page.status_code == 200
    text = page.content.decode()
    assert "Annual Board Letter" in text
    assert not any(old in text for old in OLD_LETTER), who
