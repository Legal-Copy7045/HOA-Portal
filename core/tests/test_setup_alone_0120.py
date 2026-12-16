"""A single board member does everything alone (owner 2026-12-16, 0.120.0).

"the home owners import needs to allow the single member to import
themselves as well" and "the setup mode needs to allow a single board member
to do everything, and not have to wait for other board members".

* The register import plans the sole board member's own home whether or not
  their passkey or app check is fresh, and the import asks for the check
  before it writes (before, a lapsed check quietly left the home "for another
  board member").
* The approval rules that had no setup-mode or sole-member fallback now have
  one; setup mode's real-money refusals stay (owner's choice, same day).
"""

from __future__ import annotations

import datetime
import time
from types import SimpleNamespace

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import register_import as ri
from community import services
from community.models import Account, Ownership, Person, RegisterImport
from community.tests.factories import LotFactory, make_member
from core import approval_rules, fresh_mfa, setup_mode, sole_board
from core.scoping import system_access
from documents.models import ScanResult

pytestmark = pytest.mark.django_db

HEADER = "lot,street_address,owner_name,owner_email,owner_since,ownership_type"
OPENED = (
    "board_letter.approve",
    "committee.sender_name",
    "ledger.petty_cash_count",
    "community.account_change",
    "books.opening_correction",
)


@pytest.fixture(autouse=True)
def clean_scan(monkeypatch):
    monkeypatch.setattr(ri, "scan", lambda f: (ScanResult.CLEAN, "test"))


def _fresh(client, user):
    client.force_login(user)
    session = client.session
    session[fresh_mfa.SESSION_KEY] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


def _fresh_request(user):
    return SimpleNamespace(
        user=user,
        method="POST",
        session={fresh_mfa.SESSION_KEY: [{"method": "mfa", "type": "totp", "at": time.time()}]},
        META={},
        COOKIES={},
    )


def _person(user) -> Person:
    with system_access("t"):
        return Person.objects.get(user=user)


def _upload(client, text: str) -> RegisterImport:
    upload = SimpleUploadedFile("register.csv", text.encode(), content_type="text/csv")
    client.post(reverse("register_import"), {"file": upload})
    return RegisterImport.objects.latest("id")


def _check(client, record):
    return client.get(reverse("register_import_detail", args=[record.pk]))


# --- The import --------------------------------------------------------------------------


def test_sole_member_imports_their_own_home_after_the_check_lapsed(client):
    importer = make_member(board=True)
    mine = _person(importer)
    client.force_login(importer)  # signed in, no passkey or app check just now
    text = (
        f"{HEADER}\n9,118 Fictional Lane,Me Myself,{mine.email},2018-01-05,\n"
        "10,120 Fictional Lane,Pat Imaginary,pat.imaginary@example.com,2019-06-14,\n"
    )
    record = _upload(client, text)
    page = _check(client, record)
    result = page.context["result"]
    assert result.own_lots == [] and result.alone_lots == [9]
    assert sorted(result.fill) == [9, 10]
    assert b'data-testid="alone-fresh-note"' in page.content
    assert b"left for another board member" not in page.content
    expect = page.context["fingerprint"]
    # Import without a fresh check: sent to the check, nothing written.
    response = client.post(reverse("register_import_run", args=[record.pk]), {"expect": expect})
    assert response.status_code == 302
    record.refresh_from_db()
    assert record.imported_at is None
    with system_access("t"):
        assert not Ownership.objects.exists()
    # After the check, the same plan (same fingerprint) imports their home too.
    _fresh(client, importer)
    page = _check(client, record)
    assert page.context["fingerprint"] == expect
    client.post(reverse("register_import_run", args=[record.pk]), {"expect": expect})
    record.refresh_from_db()
    assert record.imported_at is not None
    with system_access("t"):
        assert Ownership.objects.active().get(lot__number=9).person == mine
        assert Ownership.objects.active().filter(lot__number=10).exists()
    assert AuditEvent.objects.filter(action="sole_board.approved_alone").exists()


def test_sole_member_carries_their_own_homes_stage(client):
    from ledger import carried_stage

    own = LotFactory(number=71, street_address="71 Fictional Lane")
    me = make_member(board=True, lots=[own], email="board-own@example.test")
    _fresh(client, me)
    notice = (timezone.localdate() - datetime.timedelta(days=12)).isoformat()
    text = (
        f"{HEADER},collection_stage,last_notice_on,collection_citation\n"
        f"71,71 Fictional Lane,Me Myself,board-own@example.test,2019-06-14,,first,{notice},"
        "Previous manager's log\n"
    )
    record = _upload(client, text)
    page = _check(client, record)
    result = page.context["result"]
    assert result.own_stages == [] and result.alone_lots == [71]
    client.post(
        reverse("register_import_run", args=[record.pk]), {"expect": page.context["fingerprint"]}
    )
    record.refresh_from_db()
    assert record.imported_at is not None
    assert carried_stage.in_force(own.pk).stage == "first"


def test_with_a_colleague_the_own_home_is_still_left(client):
    """Not the sole board member: D65 stands, fresh check or not."""
    importer = make_member(board=True)
    make_member(board=True)
    mine = _person(importer)
    _fresh(client, importer)
    record = _upload(client, f"{HEADER}\n9,118 Fictional Lane,Me Myself,{mine.email},2018-01-05,\n")
    result = _check(client, record).context["result"]
    assert result.own_lots == [9] and result.alone_lots == []


def test_needs_fresh_counts_the_sole_members_homes():
    result = ri.Check(rows=1, lots={}, problems=[])
    assert not ri.needs_fresh(result, {})
    result.alone_lots.append(9)
    assert ri.needs_fresh(result, {})


# --- The approval rules ------------------------------------------------------------------


def test_the_opened_rows_fall_back_to_setup_mode_and_the_sole_member():
    for key in OPENED:
        entry = approval_rules.REGISTRY[key]
        for level in approval_rules.LEVELS:
            assert entry.default(approval_rules.FALLBACK_SETUP, level) is True, key
            assert entry.default(approval_rules.FALLBACK_SOLE, level) is True, key


def test_the_sole_member_completes_the_opened_rows_alone():
    sole = make_member(board=True)
    request = _fresh_request(sole)
    for key in OPENED:
        assert approval_rules.fallback(key, sole, request) == approval_rules.BASIS_SOLE, key
    # Without a fresh check, never.
    stale = SimpleNamespace(user=sole, method="POST", session={}, META={}, COOKIES={})
    for key in OPENED:
        assert approval_rules.fallback(key, sole, stale) == "", key


def test_setup_mode_still_refuses_real_money(monkeypatch):
    """Owner 2026-12-16 (decision card): "Keep refusing real money"."""
    monkeypatch.setattr(setup_mode, "on", lambda: True)
    monkeypatch.setattr(setup_mode, "moves_real_money", lambda livemode=None: True)
    with pytest.raises(setup_mode.SetupModeError):
        setup_mode.refuse_real_money("autopay")


def test_sole_member_decides_a_change_they_asked_for():
    lot = LotFactory()
    sole = make_member(board=True, lots=[lot])
    with system_access("t"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    change = services.request_account_change(
        account, action="add", name="Spouse", kind="authorized", no_login=True, actor=sole
    )
    stale = SimpleNamespace(user=sole, method="POST", session={}, META={}, COOKIES={})
    with pytest.raises(services.CommunityError):
        services.decide_account_change(change, approve=True, actor=sole, request=stale)
    fresh = _fresh_request(sole)
    with sole_board.serving(fresh):  # the middleware's current request
        services.decide_account_change(change, approve=True, actor=sole, request=fresh)
    change.refresh_from_db()
    assert change.state == "approved"


def test_with_a_colleague_the_requester_still_cannot_decide():
    lot = LotFactory()
    asker = make_member(board=True, lots=[lot])
    make_member(board=True)
    with system_access("t"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    change = services.request_account_change(
        account, action="add", name="Spouse", kind="authorized", no_login=True, actor=asker
    )
    with pytest.raises(services.CommunityError):
        services.decide_account_change(
            change, approve=True, actor=asker, request=_fresh_request(asker)
        )


def test_sole_member_fills_their_co_owners_email_recorded_alone(client):
    """Review of PR 179: the sole member's own-home email fill is recorded as
    approved alone (SoloApproval and audit), like every other own-home step."""
    from community.tests.factories import days_ago
    from core.models import SoloApproval
    from core.policy import SYSTEM

    lot = LotFactory(number=1, street_address="100 Fictional Lane")
    importer = make_member(board=True, lots=[lot])
    mine = _person(importer)
    with system_access("t"):
        spouse = Person.objects.create(display_name="Lee Imaginary", email="")
    services.record_ownership(person=spouse, lot=lot, start_date=days_ago(300), actor=SYSTEM)
    _fresh(client, importer)
    text = (
        f"{HEADER}\n1,100 Fictional Lane,{mine.display_name},{mine.email},2019-06-14,joint\n"
        "1,100 Fictional Lane,Lee Imaginary,lee.i@example.com,2019-06-14,joint\n"
    )
    record = _upload(client, text)
    page = _check(client, record)
    result = page.context["result"]
    assert result.own_emails == [] and 1 in result.alone_lots
    assert [f["lot"] for f in result.emails] == [1]
    before = SoloApproval.objects.count()
    client.post(
        reverse("register_import_run", args=[record.pk]), {"expect": page.context["fingerprint"]}
    )
    with system_access("t"):
        assert Person.objects.get(pk=spouse.pk).email == "lee.i@example.com"
    assert SoloApproval.objects.count() > before
    assert AuditEvent.objects.filter(action="sole_board.approved_alone").exists()


def test_sole_member_still_cannot_approve_a_request_that_adds_them():
    """Review of PR 179: D41's no-self-grant check stays for additions, even
    for the sole board member with a fresh check."""
    from documents.tests.helpers import pdf

    lot = LotFactory()
    owner = make_member(lots=[lot])
    sole = make_member(board=True)
    with system_access("t"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    change = services.request_account_change(
        account,
        action="add_owner",
        name="Board Member",
        email=sole.email,
        ownership_type="joint",
        deed_date=timezone.localdate(),
        deed=pdf("deed.pdf"),
        actor=owner,
    )
    fresh = _fresh_request(sole)
    with sole_board.serving(fresh), pytest.raises(services.CommunityError):
        services.decide_account_change(change, approve=True, actor=sole, request=fresh)
