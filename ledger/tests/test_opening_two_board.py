"""Full review 1228 (reviewer 2): with exactly two board members, a board member's own
home can never get its opening balance through the file. Fictional data only."""

from __future__ import annotations

import datetime

import pytest

from community.tests.factories import LotFactory, make_member
from core import delayed
from ledger import opening_import
from ledger.tests.test_opening_import import AS_OF, _entries, fresh
from payments import opening_hold

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
FIXED_DAY = datetime.date(2027, 4, 1)


def _file(w) -> bytes:
    rows = [
        ("Home", "Owed", "Paid ahead"),
        ("1 Alpha Way", "120.00", ""),
        ("2 Bravo Way", "", "40.00"),
        ("3 Charlie Way", "50.00", ""),
    ]
    return "\n".join(",".join(r) for r in rows).encode()


def _round(w, sender, agreer):
    result = opening_import.check(_file(w), as_of=AS_OF)
    lines = opening_import.lines_of(result)
    try:
        action = opening_import.send(
            actor=w[sender], request=fresh(w[sender]), lines=lines, as_of=AS_OF, citation="Res 3"
        )
    except opening_import.ImportError_ as exc:
        return f"send refused: {exc}"
    try:
        delayed.agree(action, actor=w[agreer], request=fresh(w[agreer]))
    except delayed.DelayedError as exc:
        return f"agree refused: {exc}"
    return delayed.state(action).words


def test_two_board_members_can_never_load_their_own_homes(settings):
    from community import services as community
    from core.policy import SYSTEM

    community.set_rule(
        key="golive.first_charge_on", value="2027-04-01", citation="Res 1", actor=SYSTEM
    )
    since = datetime.date(2024, 1, 1)
    w = {
        "alpha": LotFactory(street_address="1 Alpha Way"),
        "bravo": LotFactory(street_address="2 Bravo Way"),
        "charlie": LotFactory(street_address="3 Charlie Way"),
    }
    w["a"] = make_member(board=True, lots=[w["alpha"]], since=since)
    w["b"] = make_member(board=True, lots=[w["bravo"]], since=since)
    make_member(lots=[w["charlie"]], since=since)

    log = [_round(w, "a", "b")]  # charlie loads; alpha (sender's) and bravo (agreer's) wait
    assert len(_entries(w["charlie"])) == 1
    # Every order the two of them can try for the two homes that are left:
    for sender, agreer in (("b", "a"), ("a", "b"), ("b", "a"), ("a", "b")):
        log.append(_round(w, sender, agreer))
    print(log)
    waiting = opening_hold.waiting_lot_ids()
    # SHOULD: both homes loaded after the two of them each did the other's. They never are:
    assert _entries(w["alpha"]) and _entries(w["bravo"]), (
        log,
        "still waiting",
        waiting,
        "autopay held",
        [opening_hold.holds(w[k].pk) for k in ("alpha", "bravo")],
        "statement says not loaded",
        [opening_hold.balance_unknown(w[k].pk) for k in ("alpha", "bravo")],
    )
