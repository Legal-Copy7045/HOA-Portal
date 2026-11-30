"""Scenario packs: harder real-life situations played on top of the base
scenario, each with checks of its own every simulated month and at the end.

A pack is a module with:

* ``NAME`` (the ``--scenario`` name), ``TITLE`` and ``PREFERRED`` (the month
  of the run it starts in) and ``SPAN`` (the months it needs, its own
  follow-up included);
* ``plan(sc, st, day, rng)``: the day's events (``st`` is the pack's state:
  its anchor month and its notes);
* ``checks(sc, st, today, final)``: ``{check: [problems]}``, run at every
  month end and at the end of the run (``final``). Ids and amounts only,
  never names.

In an 18-month run each pack starts in its preferred month; a shorter run
moves it earlier (never before month 1) so that its span fits, or leaves it
out (reported as skipped) when the run is shorter than the pack. The engine
records each check under ``pack.<name>.<check>``, beside the daily
invariants (``invariants.py``), and stops at a break unless asked to keep
going. A pack that exposes a product bug leaves its check failing: the
simulation fixes no product code.

``--scenario`` (sim.py, run.py) picks the packs: ``all`` (default), ``none``
(the base scenario only) or names separated by commas.
"""

from __future__ import annotations

import contextlib
import datetime
from dataclasses import dataclass, field

from core.scoping import system_access
from regression.simulation.scenario.packs.names import ORDER, parse  # noqa: F401


def modules() -> dict:
    from regression.simulation.scenario.packs import (
        bank_noise,
        board_turnover,
        claim_and_project,
        contested_election,
        sale_in_collections,
        special_assessment_plans,
        year_end,
    )

    mods = {
        m.NAME: m
        for m in (
            sale_in_collections,
            contested_election,
            special_assessment_plans,
            claim_and_project,
            year_end,
            board_turnover,
            bank_noise,
        )
    }
    if tuple(mods) != ORDER:
        raise RuntimeError("scenario packs out of step with names.ORDER")
    return mods


@dataclass
class PackState:
    name: str
    title: str
    anchor: int | None  # the run month it starts in; None: does not fit
    span: int
    reason: str = ""
    notes: dict = field(default_factory=dict)
    events: int = 0

    def month(self, sc, day: datetime.date) -> int | None:
        """Months since the pack's start (0 in its first month), None before."""
        if self.anchor is None:
            return None
        m = sc.month_index(day) - self.anchor
        return m if m >= 0 else None


def anchor_for(preferred: int, span: int, months: int, needs: int = 1) -> tuple[int | None, str]:
    """The run month a pack starts in: its preferred month when it fits,
    else as late as fits (never before ``needs``, the first month it may
    start in), else None with the reason."""
    last = months - span
    if last < needs:
        return None, f"needs {span + needs} months, the run has {months}"
    return min(preferred, last), ""


class Packs:
    """The selected packs of one run."""

    def __init__(self, sc, names):
        self.sc = sc
        mods = modules()
        self.mods = {n: mods[n] for n in names}
        self.states: dict[str, PackState] = {}
        for name, mod in self.mods.items():
            if hasattr(mod, "preferred"):  # a calendar month (the year end)
                anchor = mod.preferred(sc.o)
                reason = "" if anchor is not None else "the run has no December to close"
            else:
                anchor, reason = anchor_for(
                    mod.PREFERRED, mod.SPAN, sc.o.months, getattr(mod, "EARLIEST", 1)
                )
            self.states[name] = PackState(name, mod.TITLE, anchor, mod.SPAN, reason)
        self.claimed: set[int] = set()  # lot numbers a pack has taken

    def events_for(self, day, rng) -> list:
        out = []
        for name, mod in self.mods.items():
            st = self.states[name]
            if st.month(self.sc, day) is None:
                continue
            evs = mod.plan(self.sc, st, day, rng)
            for e in evs:
                e.kind = f"pack.{name}.{e.kind}"
                e.area = f"pack:{name}"
            st.events += len(evs)
            out.extend(evs)
        return out

    def checks(self, today: datetime.date, *, final: bool):
        from regression.simulation.invariants import Result

        out = []
        for name, mod in self.mods.items():
            st = self.states[name]
            if st.month(self.sc, today) is None:
                continue
            try:
                with system_access(f"simulation pack {name}"):
                    found = mod.checks(self.sc, st, today, final) or {}
            except Exception as exc:
                found = {"checks_ran": [f"could not check: {type(exc).__name__}: {exc}"[:500]]}
            for key, problems in found.items():
                out.append(Result(f"pack.{name}.{key}", list(problems or [])))
        return out

    def summary(self) -> dict:
        return {
            name: {
                "title": st.title,
                "anchor_month": st.anchor,
                "span": st.span,
                "ran": st.anchor is not None,
                "reason": st.reason,
                "events": st.events,
            }
            for name, st in self.states.items()
        }

    # --- helpers for the packs ----------------------------------------------------------

    def claim_home(self, profiles=("on_time",), *, offset: int = 0, avoid_board=True):
        """A home for a pack alone: not claimed, not a tenant's, owners with a
        login, nobody on it on the board, away from the base scenario's sale
        homes (the end of the on-time list). None when there is none."""
        w = self.sc.world
        board = set(w.board)
        pool = []
        for profile in profiles:
            homes = [
                h
                for h in w.owner_homes(profile)
                if h.owners and h.number not in w.tenant_lots and h.number not in self.claimed
            ]
            if profile == "on_time":
                homes = homes[:-4]
            pool.extend(homes)
        if avoid_board:
            pool = [h for h in pool if not board & set(h.owners)]
        if not pool:
            return None
        home = pool[min(offset, len(pool) - 1)]
        self.claimed.add(home.number)
        return home


def ensure_owner_on_board(sc, st, *, not_people=()):
    """A board member who owns a home (the recusal and own-matter cases need
    one). Before the first owners' election the board is the declarant's
    appointees: the board then fills a vacancy with an owner (proposed by one
    member, approved by another; no self-grants). Returns (login, home)."""
    from community import services
    from community.models import BoardSeatNomination

    w = sc.world
    for u in w.board:
        if u.person.pk in not_people:
            continue
        for h in w.homes.values():
            if u in h.owners:
                return u, h
    home = sc.packs.claim_home(("on_time", "online"), offset=3)
    if home is None or len(w.board) < 2:
        return None, None
    person = home.people[0]
    proposer, approver = w.board[0], w.board[1]
    kind, obj = services.propose_board_seat(
        person=person,
        seat_type="owner_elected",
        term_start=sc.today(),
        term_end=sc.today() + datetime.timedelta(days=364),
        citation="Vacancy filled by the board (Bylaws, simulation)",
        actor=proposer,
    )
    if kind == "proposed":
        with system_access("simulation lookup"):
            nom = BoardSeatNomination.objects.get(pk=obj.pk)
        services.decide_seat_nomination(nom, approve=True, actor=approver)
    w.refresh()
    st.notes.setdefault("appointed", []).append(person.pk)
    return home.owners[0], home


@contextlib.contextmanager
def as_viewer():
    """Leave ``system_access`` for a block: pages a check opens as a person
    are scoped exactly as for that person."""
    from core import scoping

    token = scoping._system_reason.set(None)
    try:
        yield
    finally:
        scoping._system_reason.reset(token)


def day_of(st, sc, day, month_offset: int, dom: int) -> bool:
    """Whether ``day`` is day ``dom`` of the pack's month ``month_offset``."""
    return st.month(sc, day) == month_offset and day.day == dom
