"""Opening balances carried over at the hand-over (G4, go-live
plan, owner 2026-12-21; ledger/opening_import.py).

A CSV with each home's amount owed and paid ahead is checked in a dry run
(nothing posted), sent by one board member and posted by the system when a
different board member agrees: a charge for what is owed, a credit for what
was paid ahead, both dated the as-of day with the citation. A home already
loaded is refused, so a file can't be posted twice."""

from __future__ import annotations

import datetime
import time
from unittest import mock

import pytest
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import delayed
from core.scoping import system_access
from ledger import opening_import, services
from ledger.accounts import ALL
from ledger.models import EntryKind, LedgerEntry

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
FIXED_DAY = datetime.date(2027, 4, 1)
AS_OF = datetime.date(2027, 3, 31)


def fresh(user):
    request = RequestFactory().post("/")
    request.user = user
    request.session = {
        "account_authentication_methods": [{"method": "mfa", "type": "totp", "at": time.time()}]
    }
    return request


@pytest.fixture
def w():
    alpha = LotFactory(street_address="1 Alpha Way")
    bravo = LotFactory(street_address="2 Bravo Way")
    charlie = LotFactory(street_address="3 Charlie Way")
    since = datetime.date(2024, 1, 1)
    return {
        "a": make_member(board=True),
        "b": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "alpha": alpha,
        "bravo": bravo,
        "charlie": charlie,
        "owner": make_member(lots=[alpha], since=since),
        "owner_b": make_member(lots=[bravo], since=since),
    }


def _csv(w, rows=None) -> bytes:
    rows = rows or [
        ("Home", "Owed", "Paid ahead"),
        (str(w["alpha"].number), "120.00", ""),
        ("2 Bravo Way", "", "$40.00"),
    ]
    return "\n".join(",".join(r) for r in rows).encode()


def _entries(lot):
    return list(
        LedgerEntry.objects.unscoped("t")
        .filter(lot=lot, reference__startswith=opening_import.REF_PREFIX)
        .order_by("id")
    )


# --- The dry run ---------------------------------------------------------------------------


def test_the_check_reads_homes_by_number_or_address_and_posts_nothing(w):
    result = opening_import.check(_csv(w), as_of=AS_OF)
    assert result.ok
    assert result.owed_cents == 12_000 and result.prepaid_cents == 4_000
    assert result.homes == 2
    assert "3 Charlie Way" in result.missing
    assert not LedgerEntry.objects.unscoped("t").filter(reference__startswith="opening:").exists()


@pytest.mark.parametrize(
    ("row", "problem"),
    [
        (("99 Nowhere Lane", "10.00", ""), "No home"),
        (("1 Alpha Way", "ten", ""), "Amount"),
        (("1 Alpha Way", "-5.00", ""), "negative"),
    ],
)
def test_a_bad_row_is_named_and_blocks_the_file(w, row, problem):
    result = opening_import.check(_csv(w, [("Home", "Owed", "Paid"), row]), as_of=AS_OF)
    assert not result.ok
    assert problem in result.rows[0].problem


def test_a_blank_home_never_matches_a_home_without_an_address(w):
    LotFactory(street_address="")
    result = opening_import.check(
        _csv(w, [("Home", "Owed", "Paid"), ("", "5.00", "")]), as_of=AS_OF
    )
    assert not result.ok and "blank" in result.rows[0].problem


def test_a_first_row_naming_a_home_is_checked_not_taken_for_a_header(w):
    result = opening_import.check(_csv(w, [("1 Alpha Way", "ten", "")]), as_of=AS_OF)
    assert not result.ok and result.rows and "Amount" in result.rows[0].problem


def test_a_home_listed_twice_is_refused(w):
    rows = [(str(w["alpha"].number), "1.00", ""), ("1 Alpha Way", "2.00", "")]
    result = opening_import.check(_csv(w, rows), as_of=AS_OF)
    assert not result.ok and "twice" in result.rows[1].problem


def test_the_as_of_day_is_needed_and_never_in_the_future(w):
    assert not opening_import.check(_csv(w), as_of=None).ok
    assert not opening_import.check(_csv(w), as_of=FIXED_DAY + datetime.timedelta(days=1)).ok


def test_an_empty_or_unreadable_file_is_refused(w):
    assert not opening_import.check(b"", as_of=AS_OF).ok
    assert not opening_import.check(b"\xff\xfe\x00bad", as_of=AS_OF).ok


# --- Two board members -------------------------------------------------------------------


def _send(w, actor=None):
    actor = actor or w["a"]
    result = opening_import.check(_csv(w), as_of=AS_OF)
    return opening_import.send(
        actor=actor,
        request=fresh(actor),
        lines=opening_import.lines_of(result),
        as_of=AS_OF,
        citation="Board resolution 2027-03",
    )


def test_sending_posts_nothing_until_a_different_board_member_agrees(w):
    action = _send(w)
    assert delayed.state(action).state == delayed.WAITING_AGREEMENT
    assert _entries(w["alpha"]) == []
    with pytest.raises(delayed.DelayedError):
        delayed.agree(action, actor=w["a"], request=fresh(w["a"]))
    delayed.agree(action, actor=w["b"], request=fresh(w["b"]))
    (owed,) = _entries(w["alpha"])
    (paid,) = _entries(w["bravo"])
    assert owed.kind == EntryKind.OTHER_CHARGE and owed.amount_cents == 12_000
    assert paid.kind == EntryKind.CREDIT and paid.amount_cents == -4_000
    for entry in (owed, paid):
        assert entry.posted_on == AS_OF
        assert entry.reference == f"opening:{action.pk}"
        assert entry.description.startswith(opening_import.WORDS)
        assert "Board resolution 2027-03" in entry.description
    assert services.balance(w["alpha"].pk, account=ALL) == 12_000
    assert AuditEvent.objects.filter(
        action="ledger.opening_import_posted", metadata__homes=2, metadata__owed_cents=12_000
    ).exists()


def test_a_home_is_never_loaded_twice(w):
    action = _send(w)
    delayed.agree(action, actor=w["b"], request=fresh(w["b"]))
    result = opening_import.check(_csv(w), as_of=AS_OF)
    # The same file checks again with every loaded home left out (D65's
    # second pass), so nothing is left to send.
    assert not result.ok
    assert result.rows[0].skipped and not result.rows[0].problem
    assert opening_import.lines_of(result) == []
    with pytest.raises(opening_import.ImportError_):
        opening_import.send(
            actor=w["a"],
            request=fresh(w["a"]),
            lines=[[w["alpha"].pk, 100, 0]],
            as_of=AS_OF,
            citation="Again",
        )


def test_a_citation_is_needed(w):
    result = opening_import.check(_csv(w), as_of=AS_OF)
    with pytest.raises(opening_import.ImportError_, match="citation"):
        opening_import.send(
            actor=w["a"],
            request=fresh(w["a"]),
            lines=opening_import.lines_of(result),
            as_of=AS_OF,
            citation=" ",
        )


def test_lines_are_checked_again_when_sent(w):
    for bad in ([[w["alpha"].pk, -1, 0]], [[999_999, 100, 0]], [[w["alpha"].pk, 1, 0]] * 2, []):
        with pytest.raises(opening_import.ImportError_):
            opening_import.send(
                actor=w["a"], request=fresh(w["a"]), lines=bad, as_of=AS_OF, citation="x"
            )


@pytest.mark.parametrize("who", ["manager", "owner"])
def test_only_a_board_member_sends(w, who):
    with pytest.raises((PermissionDenied, opening_import.ImportError_)):
        _send(w, actor=w[who])


# --- Own homes (D65): never posted by their own board member --------------------------------


@pytest.fixture
def owners_on_board(w):
    since = datetime.date(2024, 1, 1)
    w["a_home"] = make_member(board=True, lots=[w["alpha"]], since=since)
    w["b_home"] = make_member(board=True, lots=[w["bravo"]], since=since)
    return w


def test_the_sender_s_own_home_is_left_out(owners_on_board):
    w = owners_on_board
    action = _send(w, actor=w["a_home"])
    assert [line[0] for line in action.payload["lines"]] == [w["bravo"].pk]
    assert "your own home left out" in action.summary


def test_a_file_of_only_one_s_own_home_is_refused(owners_on_board):
    w = owners_on_board
    with pytest.raises(opening_import.ImportError_, match=r"your own.*until one joins the board"):
        opening_import.send(
            actor=w["a_home"],
            request=fresh(w["a_home"]),
            lines=[[w["alpha"].pk, 100, 0]],
            as_of=AS_OF,
            citation="x",
        )


def test_the_agreeing_member_s_own_home_is_left_out_and_others_load_it_later(owners_on_board):
    w = owners_on_board
    action = _send(w, actor=w["a_home"])  # alpha (the sender's) left out
    delayed.agree(action, actor=w["b_home"], request=fresh(w["b_home"]))
    # bravo is the agreeing member's own: left out too, so nothing posted
    assert _entries(w["bravo"]) == [] and _entries(w["alpha"]) == []
    # Two other board members load both from the same file.
    action = _send(w, actor=w["a"])
    delayed.agree(action, actor=w["b"], request=fresh(w["b"]))
    assert len(_entries(w["alpha"])) == 1 and len(_entries(w["bravo"])) == 1


def test_the_agree_card_lists_each_home_and_marks_the_viewer_s_own(client, owners_on_board):
    w = owners_on_board
    _send(w, actor=w["a"])
    _fresh_client(client, w["b_home"])
    page = client.get(reverse("ledger_opening_import")).content.decode()
    assert 'data-testid="opening-import-waiting-lines"' in page
    assert w["alpha"].label in page and w["bravo"].label in page
    assert "Your home: left out when you agree" in page


def test_a_home_sold_after_the_as_of_day_is_still_the_seller_s_own(w):
    """The balance lands on the account of whoever owned the home on the
    as-of day, so a board member who sold it since neither sends nor agrees it."""
    from community.models import Ownership
    from ledger.accounts import account_on

    seller = make_member(board=True, lots=[w["alpha"]], since=datetime.date(2024, 1, 1))
    with system_access("t"):
        Ownership.objects.filter(lot=w["alpha"], person=seller.person).update(
            end_date=AS_OF + datetime.timedelta(days=1)
        )
    ids = [w["alpha"].pk, w["bravo"].pk]
    # A co-owner taken off the deed before the day is still tied to the account.
    left = make_member(board=True, lots=[w["bravo"]], since=datetime.date(2024, 1, 1))
    with system_access("t"):
        Ownership.objects.filter(lot=w["bravo"], person=left.person).update(
            end_date=AS_OF - datetime.timedelta(days=30),
            account_id=account_on(w["bravo"].pk, AS_OF),
        )
    left = type(left).objects.get(pk=left.pk)
    assert opening_import.own_lot_ids(left, ids, AS_OF) == {w["bravo"].pk}
    seller = type(seller).objects.get(pk=seller.pk)
    assert opening_import.own_lot_ids(seller, ids) == set()
    assert opening_import.own_lot_ids(seller, ids, AS_OF) == {w["alpha"].pk}
    action = _send(w, actor=w["a"])
    marked = {x["label"]: x["yours"] for x in opening_import.waiting_lines(action, seller)}
    assert marked[w["alpha"].label] and not marked[w["bravo"].label]
    delayed.agree(action, actor=seller, request=fresh(seller))
    assert _entries(w["alpha"]) == [] and len(_entries(w["bravo"])) == 1


# --- The page ------------------------------------------------------------------------------


def _fresh_client(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time()}
    ]
    session.save()


def test_the_page_checks_sends_and_the_second_board_member_posts(client, w):
    _fresh_client(client, w["a"])
    url = reverse("ledger_opening_import")
    assert client.get(url).status_code == 200
    page = client.post(
        url,
        {
            "step": "check",
            "as_of": AS_OF.isoformat(),
            "file": SimpleUploadedFile("balances.csv", _csv(w), content_type="text/csv"),
        },
    ).content.decode()
    assert 'data-testid="opening-import-send"' in page
    assert "$120.00" in page and "$40.00" in page
    client.post(url, _send_post(client))
    waiting = opening_import.pending()
    assert waiting is not None and _entries(w["alpha"]) == []
    _fresh_client(client, w["b"])
    page = client.get(url).content.decode()
    assert 'data-testid="opening-import-agree"' in page
    client.post(reverse("delayed_action", args=[waiting.pk, "agree"]))
    assert len(_entries(w["alpha"])) == 1


def test_a_send_without_a_clean_check_is_refused(client, w):
    _fresh_client(client, w["a"])
    response = client.post(reverse("ledger_opening_import"), {"step": "send", "citation": "x"})
    assert response.status_code == 400
    assert opening_import.pending() is None


@pytest.mark.parametrize("who", ["manager", "owner"])
def test_the_page_is_the_boards(client, w, who):
    client.force_login(w[who])
    assert client.get(reverse("ledger_opening_import")).status_code == 403


# --- Release 0.155 stand-in fixes ------------------------------------------------------------


def test_a_closed_as_of_month_is_refused_in_the_dry_run_and_when_sent(w, monkeypatch):
    # SIR-502: refused before a second board member agrees, never after.
    monkeypatch.setattr(opening_import, "closed_month", lambda day: True)
    result = opening_import.check(_csv(w), as_of=AS_OF)
    assert not result.ok
    assert any("closed month (March 2027)" in p for p in result.problems)
    with pytest.raises(opening_import.ImportError_, match="closed month"):
        opening_import.send(
            actor=w["a"],
            request=fresh(w["a"]),
            lines=[[w["alpha"].pk, 12000, 0]],
            as_of=AS_OF,
            citation="Resolution 2027-01 (test)",
        )


def test_a_file_with_nothing_left_to_post_says_so(w):
    # SIR-508: only $0 rows: no Send, and the reason is named.
    rows = [("Home", "Owed", "Paid ahead"), (str(w["alpha"].number), "0", "")]
    result = opening_import.check(_csv(w, rows), as_of=AS_OF)
    assert not result.ok
    assert any(p.startswith("Nothing to post") for p in result.problems)


def test_the_finance_overview_counts_only_balances_not_reversed(w, monkeypatch):
    # SIR-507: the card counts what the import page treats as loaded.
    from ledger import finance_overview

    monkeypatch.setattr(opening_import, "loaded_lot_ids", lambda: {w["alpha"].pk})
    monkeypatch.setattr(opening_import, "pending", lambda: None)
    assert finance_overview._opening_import(None) == "Loaded for 1 home."


def _send_post(client, draft=None):
    draft = draft or client.session["ledger_opening_import"]["draft"]
    return {"step": "send", "draft": draft, "citation": "Board resolution 2027-03"}


def _checked(client, w, rows):
    data = SimpleUploadedFile("balances.csv", _csv(w, rows), content_type="text/csv")
    client.post(
        reverse("ledger_opening_import"),
        {"step": "check", "as_of": AS_OF.isoformat(), "file": data},
    )
    return client.session["ledger_opening_import"]["draft"]


def test_a_file_checked_in_another_tab_is_not_sent_for_this_one(client, w):
    """#452: the balances sent are the ones the page showed."""
    _fresh_client(client, w["a"])
    first = _checked(client, w, [("1 Alpha Way", "10.00", "")])
    second = _checked(client, w, [("1 Alpha Way", "99.00", "")])
    assert first != second
    response = client.post(reverse("ledger_opening_import"), _send_post(client, first))
    assert response.status_code == 400 and opening_import.pending() is None
    assert "Another file was checked after this one" in response.content.decode()


def test_a_long_address_is_looked_up_in_full(w):
    lot = w["alpha"]
    lot.street_address = "1 " + "Very Long Fictional Name " * 4 + "Lane"
    lot.save(update_fields=["street_address"])
    result = opening_import.check(
        f"Home,Owed,Paid\n{lot.street_address},5.00,".encode(), as_of=AS_OF
    )
    assert result.ok and result.rows[0].lot_id == lot.pk and len(result.rows[0].home) == 80


def test_agreeing_to_what_can_no_longer_be_posted_says_why(client, w, monkeypatch):
    """#452: "Agreed." hid that nothing was posted."""
    _fresh_client(client, w["a"])
    _checked(client, w, None)
    client.post(reverse("ledger_opening_import"), _send_post(client))
    waiting = opening_import.pending()

    def closed(*args, **kwargs):
        from ledger.services import LedgerError

        raise LedgerError("the month was closed")

    monkeypatch.setattr(opening_import, "_post_lines", closed)
    _fresh_client(client, w["b"])
    page = client.post(
        reverse("delayed_action", args=[waiting.pk, "agree"]), follow=True
    ).content.decode()
    assert "Not done: Nothing was posted: the month was closed" in page
    assert _entries(w["alpha"]) == []


def test_a_day_no_owner_account_covers_is_warned_about(w):
    """Catch-up #440 (BUG-002): the balance would be posted to no owner's account."""
    early = opening_import.check(_csv(w), as_of=AS_OF)
    assert not any("No owner account covers" in x for x in early.warnings)
    from ledger import accounts

    with mock.patch.object(accounts, "account_on", return_value=None):
        late = opening_import.check(_csv(w), as_of=AS_OF)
    (warning,) = [x for x in late.warnings if "No owner account covers" in x]
    assert w["alpha"].label in warning and w["bravo"].label in warning
    assert "3 Charlie Way" not in warning


def test_a_home_with_one_of_two_entries_reversed_says_what_to_do(w):
    """Catch-up #426 (SIR-005): it stays loaded, and the check says why."""
    rows = [("1 Alpha Way", "120.00", "40.00"), ("2 Bravo Way", "10.00", "")]
    result = opening_import.check(_csv(w, rows), as_of=AS_OF)
    action = opening_import.send(
        actor=w["a"],
        request=fresh(w["a"]),
        lines=opening_import.lines_of(result),
        as_of=AS_OF,
        citation="Board resolution 2027-03",
    )
    delayed.agree(action, actor=w["b"], request=fresh(w["b"]))
    owed, paid = _entries(w["alpha"])
    services.reverse_entry(owed, actor=w["a"], reason="Wrong amount")
    alpha, bravo = opening_import.check(_csv(w, rows), as_of=AS_OF).rows
    assert alpha.skipped == opening_import.PART_REVERSED
    assert bravo.skipped == "Already loaded: left out."
    services.reverse_entry(paid, actor=w["a"], reason="Wrong amount")
    alpha = opening_import.check(_csv(w, rows), as_of=AS_OF).rows[0]
    assert not alpha.skipped and not alpha.problem
    # Loaded again with the right figure: a whole earlier import reversed is no part of one.
    again = opening_import.check(_csv(w, [("1 Alpha Way", "100.00", "")]), as_of=AS_OF)
    action = opening_import.send(
        actor=w["a"],
        request=fresh(w["a"]),
        lines=opening_import.lines_of(again),
        as_of=AS_OF,
        citation="Board resolution 2027-03",
    )
    delayed.agree(action, actor=w["b"], request=fresh(w["b"]))
    alpha = opening_import.check(_csv(w, rows), as_of=AS_OF).rows[0]
    assert alpha.skipped == "Already loaded: left out."


def test_a_balance_moved_to_another_account_is_still_loaded(w):
    """#609: a sale recorded with an earlier date reverses the entry and posts a copy."""
    from ledger.models import LedgerEntry

    rows = [("1 Alpha Way", "120.00", "")]
    result = opening_import.check(_csv(w, rows), as_of=AS_OF)
    action = opening_import.send(
        actor=w["a"],
        request=fresh(w["a"]),
        lines=opening_import.lines_of(result),
        as_of=AS_OF,
        citation="Board resolution 2027-03",
    )
    delayed.agree(action, actor=w["b"], request=fresh(w["b"]))
    (owed,) = _entries(w["alpha"])
    services.reverse_entry(owed, actor=w["a"], reason="Moved")
    keep = ("lot_id", "kind", "amount_cents", "reference", "posted_on", "account_id")
    fields = {f: getattr(owed, f) for f in keep}
    with system_access("t"):
        LedgerEntry.objects.create(moved_from=owed, description=owed.description, **fields)
    (alpha,) = opening_import.check(_csv(w, rows), as_of=AS_OF).rows
    assert alpha.skipped == "Already loaded: left out."


def test_the_took_effect_email_names_the_homes_still_to_load(owners_on_board, monkeypatch):
    """Catch-up #426 (SIR-102, SIR-605): the sender's home and the agreeing member's."""
    w = owners_on_board
    told = []
    monkeypatch.setattr(delayed, "tell_board", lambda subject, body, link="": told.append(body))
    rows = [("1 Alpha Way", "1.00", ""), ("2 Bravo Way", "2.00", ""), ("3 Charlie Way", "3.00", "")]
    result = opening_import.check(_csv(w, rows), as_of=AS_OF)
    action = opening_import.send(
        actor=w["a_home"],
        request=fresh(w["a_home"]),
        lines=opening_import.lines_of(result),
        as_of=AS_OF,
        citation="Board resolution 2027-03",
    )
    delayed.agree(action, actor=w["b_home"], request=fresh(w["b_home"]))
    assert len(_entries(w["charlie"])) == 1
    done = told[-1]
    assert done.startswith("Took effect:") and "Still to load" in done
    assert w["alpha"].label in done and w["bravo"].label in done
    assert w["charlie"].label not in done
    # Another two load the rest: nothing is left to name.
    result = opening_import.check(_csv(w, rows), as_of=AS_OF)
    action = opening_import.send(
        actor=w["a"],
        request=fresh(w["a"]),
        lines=opening_import.lines_of(result),
        as_of=AS_OF,
        citation="Board resolution 2027-03",
    )
    delayed.agree(action, actor=w["b"], request=fresh(w["b"]))
    assert told[-1].startswith("Took effect:") and "Still to load" not in told[-1]
