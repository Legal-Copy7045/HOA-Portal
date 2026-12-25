"""Signed copies of online amendment ballots (owner 2026-12-19, "a signed
form sent to the owner and kept as a copy"): each online submission makes
the ballot form as recorded, sealed when the seal is set up (else marked not
sealed), kept for the home's owners only and emailed to the owner who
voted. The board side never opens a copy (it sees turnout only)."""

import datetime

import pytest
import time_machine
from django.core import mail
from django.db import DatabaseError, transaction
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, days_ago, make_member
from core.policy import SYSTEM
from core.tests.pdftext import pdf_text
from documents import esign_seal
from governance import amendment_copies, amendments
from governance.models import AmendmentBallotCopy
from governance.tests import test_amendments as base
from governance.tests.test_amendments import _ballot, _change, _home, _open, _person

pytestmark = pytest.mark.django_db
w = base.w


@pytest.fixture(autouse=True)
def _memory_files(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    }


@pytest.fixture
def seal_on(w):
    from core import credentials

    admin = make_member(roles=[Role.SYSADMIN])
    change = esign_seal.save_certificate(admin, esign_seal.make_self_signed(), source="self_signed")
    if change.approvals_needed:
        credentials.decide(w["board"], change, "approve")
    # Past the Approval rules' wait for a key change, if any.
    with time_machine.travel(
        timezone.now() + datetime.timedelta(hours=change.wait_hours, minutes=1), tick=True
    ):
        credentials.forget()
        info = esign_seal.configured()
        assert info is not None
        yield info


def _two(w):
    ballot = _open(
        w,
        _ballot(
            w,
            _change(),
            _change(document="declaration", section="13.1", current_text="A", proposed_text="B"),
        ),
    )
    return ballot, amendments.amendments(ballot)


def _copies(ballot):
    return list(AmendmentBallotCopy.objects.unscoped("test").filter(ballot=ballot))


def _data(copy) -> bytes:
    found = amendment_copies.file_of(copy)
    with found.file.open("rb") as handle:
        return handle.read()


def _cast(ballot, owner, choices, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        amendments.cast(ballot, lot_id=_home(owner), choices=choices, actor=owner)


def test_an_online_vote_makes_a_copy_kept_and_emailed_to_the_voter(
    w,
    django_capture_on_commit_callbacks,
):
    ballot, (first, second) = _two(w)
    owner = w["owners"][0]
    mail.outbox.clear()
    _cast(ballot, owner, {first.pk: "for"}, django_capture_on_commit_callbacks)
    (copy,) = _copies(ballot)
    assert copy.lot_id == _home(owner) and copy.number == 1 and copy.cast_by == owner
    assert not copy.sealed and copy.seal_certificate_sha256 == ""
    data = _data(copy)
    assert data.startswith(b"%PDF")
    text = pdf_text(data)
    assert "Ballot as recorded" in text and "Not sealed" in text
    assert "[ X ] FOR" in text and "Not answered yet" in text
    assert _person(owner).display_name in text
    sent = [m for m in mail.outbox if m.attachments]
    assert len(sent) == 1 and sent[0].to == [owner.email]
    _name, content, kind = sent[0].attachments[0]
    assert kind == "application/pdf" and content == data
    assert "not sealed" in sent[0].body
    assert AuditEvent.objects.filter(action="amendment.copy_made").count() == 1

    # The second submission: copy 2, every answer so far.
    _cast(ballot, owner, {second.pk: "against"}, django_capture_on_commit_callbacks)
    copies = _copies(ballot)
    assert [c.number for c in copies] == [1, 2]
    text = pdf_text(_data(copies[1]))
    assert "[ X ] FOR" in text and "[ X ] AGAINST" in text and "Not answered yet" not in text
    assert len(copies[1].ballot_ids) == 2


def test_with_the_seal_set_up_the_copy_is_sealed(
    w,
    seal_on,
    django_capture_on_commit_callbacks,
):
    from core import credentials

    ballot, (first, _second) = _two(w)
    owner = w["owners"][0]
    _cast(ballot, owner, {first.pk: "against"}, django_capture_on_commit_callbacks)
    (copy,) = _copies(ballot)
    assert copy.sealed and copy.seal_certificate_sha256 == seal_on.sha256
    data = _data(copy)
    status = esign_seal.validate(data, trust_pem=credentials.get(esign_seal.CERT_NAME))
    assert status.present and status.intact and status.unchanged
    assert "Sealed with the association's digital seal" in pdf_text(data)


def test_only_the_homes_owners_open_a_copy(w, client, django_capture_on_commit_callbacks):
    ballot, (first, _second) = _two(w)
    owner = w["owners"][0]
    from community.models import Lot

    co_owner = make_member(lots=[Lot.objects.unscoped("t").get(pk=_home(owner))])
    _cast(ballot, owner, {first.pk: "for"}, django_capture_on_commit_callbacks)
    (copy,) = _copies(ballot)
    url = reverse("amendment_copy_file", args=[ballot.pk, copy.pk])
    for user in (owner, co_owner):
        client.force_login(user)
        page = client.get(reverse("amendment_ballot", args=[ballot.pk])).content.decode()
        assert 'data-testid="ballot-copy"' in page
        response = client.get(url)
        assert response.status_code == 200
        assert response["Cache-Control"] == "private, no-store"
    # Another owner, the board, the manager and the teller: a 404, and no
    # copy on the page (the board sees turnout only).
    teller = w["owners"][3]
    for user in (w["owners"][1], w["board"], w["manager"], teller):
        client.force_login(user)
        assert client.get(url).status_code == 404
        page = client.get(reverse("amendment_ballot", args=[ballot.pk])).content.decode()
        assert 'data-testid="ballot-copy"' not in page
    assert AmendmentBallotCopy.objects.for_user(w["board"]).count() == 0


def test_a_board_member_sees_their_own_homes_copy_only(
    w, client, django_capture_on_commit_callbacks
):
    ballot, (first, _second) = _two(w)
    board = w["board"]
    _cast(ballot, board, {first.pk: "for"}, django_capture_on_commit_callbacks)
    _cast(ballot, w["owners"][0], {first.pk: "for"}, django_capture_on_commit_callbacks)
    mine = list(AmendmentBallotCopy.objects.for_user(board))
    assert [c.lot_id for c in mine] == [_home(board)]


def test_a_failed_copy_never_stops_the_vote_and_the_owner_can_make_it(
    w,
    client,
    monkeypatch,
    django_capture_on_commit_callbacks,
):
    from governance.models import Ballot

    ballot, (first, _second) = _two(w)
    owner = w["owners"][0]

    def broken(*args, **kwargs):
        raise RuntimeError("renderer down")

    monkeypatch.setattr(amendment_copies, "_render", broken)
    _cast(ballot, owner, {first.pk: "for"}, django_capture_on_commit_callbacks)
    assert Ballot.objects.unscoped("t").filter(lot_id=_home(owner)).count() == 1
    assert _copies(ballot) == []
    assert AuditEvent.objects.filter(action="amendment.copy_failed").count() == 1
    monkeypatch.undo()

    client.force_login(owner)
    page = client.get(reverse("amendment_ballot", args=[ballot.pk])).content.decode()
    assert 'data-testid="copy-missing"' in page
    # Someone else can't make it.
    other = w["owners"][1]
    client.force_login(other)
    response = client.post(reverse("amendment_copy_make", args=[ballot.pk]), {"lot": _home(owner)})
    assert response.status_code == 404
    client.force_login(owner)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            reverse("amendment_copy_make", args=[ballot.pk]), {"lot": _home(owner)}
        )
    assert response.status_code == 302
    assert len(_copies(ballot)) == 1
    assert [m.to for m in mail.outbox if m.attachments] == [[owner.email]]
    page = client.get(reverse("amendment_ballot", args=[ballot.pk])).content.decode()
    assert 'data-testid="copy-missing"' not in page
    # Nothing new to copy: a second press makes nothing.
    response = client.post(reverse("amendment_copy_make", args=[ballot.pk]), {"lot": _home(owner)})
    assert response.status_code == 404 and len(_copies(ballot)) == 1


def test_a_buyer_never_sees_how_the_seller_voted(w, client, django_capture_on_commit_callbacks):
    ballot, (first, _second) = _two(w)
    seller = w["owners"][0]
    lot_id = _home(seller)
    _cast(ballot, seller, {first.pk: "for"}, django_capture_on_commit_callbacks)
    (old,) = _copies(ballot)
    buyer = make_member()
    from community.models import Lot

    community.transfer_lot(
        Lot.objects.unscoped("t").get(pk=lot_id),
        new_owners=[_person(buyer)],
        transfer_date=days_ago(0),
        actor=SYSTEM,
    )
    client.force_login(buyer)
    assert client.get(reverse("amendment_copy_file", args=[ballot.pk, old.pk])).status_code == 404
    page = client.get(reverse("amendment_ballot", args=[ballot.pk])).content.decode()
    assert 'data-testid="copy-missing"' not in page
    # Their own copy still scopes to the seller's time (they lose the votes
    # pages with the home; the copy they were emailed is theirs).
    assert AmendmentBallotCopy.objects.for_user(seller).filter(pk=old.pk).exists()
    assert not AmendmentBallotCopy.objects.for_user(buyer).filter(pk=old.pk).exists()


def test_copies_are_never_changed(w, django_capture_on_commit_callbacks):
    ballot, (first, _second) = _two(w)
    owner = w["owners"][0]
    _cast(ballot, owner, {first.pk: "for"}, django_capture_on_commit_callbacks)
    (copy,) = _copies(ballot)
    with pytest.raises((DatabaseError, Exception)), transaction.atomic():
        AmendmentBallotCopy.objects.unscoped("t").filter(pk=copy.pk).update(sealed=True)
    from django.db import connection

    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cur:
        cur.execute(
            "UPDATE governance_amendmentballotcopy SET sealed = true WHERE id = %s", [copy.pk]
        )


def test_no_copy_for_a_paper_ballot_or_a_home_with_nothing_new(w):
    ballot, _rows = _two(w)
    owner = w["owners"][0]
    with pytest.raises(amendment_copies.CopyError):
        amendment_copies.make(ballot, lot_id=_home(owner), actor=owner)
    other_lot = LotFactory()
    with pytest.raises(amendment_copies.CopyError):
        amendment_copies.make(ballot, lot_id=other_lot.pk, actor=owner)


def test_a_co_owner_who_joins_later_never_sees_how_the_home_voted_before(
    w, client, django_capture_on_commit_callbacks
):
    """Release 0.142 review BUG-001: a copy made after a co-owner joins still
    prints the answers cast before; that co-owner never opens it."""
    from community.models import Lot

    ballot, (first, second) = _two(w)
    owner = w["owners"][0]
    lot = Lot.objects.unscoped("t").get(pk=_home(owner))
    _cast(ballot, owner, {first.pk: "for"}, django_capture_on_commit_callbacks)
    newcomer = make_member()
    # Two days later (ownership is by the day) the newcomer joins and the
    # owner answers the second question.
    with time_machine.travel(timezone.now() + datetime.timedelta(days=2), tick=True):
        community.record_ownership(
            person=_person(newcomer), lot=lot, start_date=timezone.localdate(), actor=SYSTEM
        )
        _cast(ballot, owner, {second.pk: "against"}, django_capture_on_commit_callbacks)
        _check_newcomer(ballot, owner, newcomer, client)


def _check_newcomer(ballot, owner, newcomer, client):
    copies = sorted(_copies(ballot), key=lambda c: c.number)
    assert len(copies) == 2
    client.force_login(newcomer)
    for copy in copies:
        url = reverse("amendment_copy_file", args=[ballot.pk, copy.pk])
        assert client.get(url).status_code == 404
    assert amendment_copies.visible(ballot, newcomer) == []
    # The owner who voted keeps both.
    assert {c.pk for c in amendment_copies.visible(ballot, owner)} == {c.pk for c in copies}


def test_a_buyers_copy_counts_the_sellers_answers_without_showing_them(
    w, django_capture_on_commit_callbacks
):
    """Catch-up #295 BUG-002: a question the seller answered is "already
    answered" on the buyer's copy and counts in "Answered so far"; its choice
    is never printed."""
    ballot, (first, second) = _two(w)
    seller = w["owners"][0]
    lot_id = _home(seller)
    _cast(ballot, seller, {first.pk: "against"}, django_capture_on_commit_callbacks)
    buyer = make_member()
    from community.models import Lot

    with time_machine.travel(timezone.now() + datetime.timedelta(days=2), tick=False):
        community.transfer_lot(
            Lot.objects.unscoped("t").get(pk=lot_id),
            new_owners=[_person(buyer)],
            transfer_date=timezone.localdate(),
            actor=SYSTEM,
        )
        with django_capture_on_commit_callbacks(execute=True):
            amendments.cast(ballot, lot_id=lot_id, choices={second.pk: "for"}, actor=buyer)
    mine = [c for c in _copies(ballot) if c.cast_by == buyer]
    assert len(mine) == 1
    text = pdf_text(_data(mine[0]))
    assert "Answered so far: 2 of 2" in text
    assert "Already answered for this home before your ownership" in text
    assert "Not answered yet" not in text
    assert text.count("[ X ]") == 1  # only the buyer's own FOR


def test_a_proxy_holders_copy_never_says_before_your_ownership(w):
    """Review SIR-006: someone who isn't an owner sees "by someone else"."""
    ballot, (first, _second) = _two(w)
    from community.models import Lot

    lot = Lot.objects.unscoped("t").get(pk=_home(w["owners"][0]))
    fill = {
        "number": 1,
        "voter": "Pat Proxy (demo)",
        "made_at": timezone.now(),
        "rows": {},
        "paper": set(),
        "sealed": False,
        "earlier": frozenset({first.pk}),
    }
    proxy = " ".join(str(p) for p in amendment_copies.paragraphs(ballot, lot, owner=False, **fill))
    assert "by someone else" in proxy and "before your ownership" not in proxy
    owner = " ".join(str(p) for p in amendment_copies.paragraphs(ballot, lot, **fill))
    assert "before your ownership" in owner


def test_a_recovered_copy_belongs_to_the_owner_who_made_it(
    w, client, monkeypatch, django_capture_on_commit_callbacks
):
    """CodeRabbit sweep (governance): when a later co-owner's copy failed
    and an earlier owner makes it again, the copy (with the earlier owner's
    view of the home) is the earlier owner's: never emailed to or opened by
    the newcomer."""
    from community.models import Lot

    ballot, (first, second) = _two(w)
    owner = w["owners"][0]
    lot = Lot.objects.unscoped("t").get(pk=_home(owner))
    _cast(ballot, owner, {first.pk: "for"}, django_capture_on_commit_callbacks)
    newcomer = make_member()
    with time_machine.travel(timezone.now() + datetime.timedelta(days=2), tick=True):
        community.record_ownership(
            person=_person(newcomer), lot=lot, start_date=timezone.localdate(), actor=SYSTEM
        )

        def broken(*args, **kwargs):
            raise RuntimeError("renderer down")

        monkeypatch.setattr(amendment_copies, "_render", broken)
        with django_capture_on_commit_callbacks(execute=True):
            amendments.cast(ballot, lot_id=lot.pk, choices={second.pk: "against"}, actor=newcomer)
        monkeypatch.undo()
        mail.outbox.clear()
        with django_capture_on_commit_callbacks(execute=True):
            copy = amendment_copies.make(ballot, lot_id=lot.pk, actor=owner)
        assert copy.cast_by_id == owner.pk
        assert [m.to for m in mail.outbox if m.attachments] == [[owner.email]]
        assert not amendment_copies.may_open(copy, newcomer)
