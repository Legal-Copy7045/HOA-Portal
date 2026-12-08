"""The scenario: what the community does, day by day, through the services.

``Scenario.events_for(day, rng)`` returns the day's events. The plan reads the
database (what is open, who owes what) and the day's seeded RNG, so the same
seed gives the same history. Each area is a module with ``plan(sc, day, rng)``:

* ``setup``: the first day: the board sets the community up (rules, features,
  books, bank, budget, reserve plan, vendors, contracts, staff, neighbours);
* ``money``: assessments and payments by profile, deposits, online and
  automatic payments, Stripe payouts, the bank's own lines, invoices and
  vendor checks, reimbursements, collections (letters, legal, lien, release,
  payment plan), interest, special assessment, budget preparation, reserve
  spending, an injected close problem and its fix, the year end;
* ``people``: meetings, the annual meeting and election (secret ballot,
  board turnover), votes, surveys, announcements, ARC requests with neighbour
  acknowledgements and recusal, violations, owner and records requests,
  reservations, RSVPs, home sales with resale certificates, vendor
  onboarding, insurance claim, capital project, renewals, probes;
* ``adversarial``: fraud and control bypasses as every role, at the
  application and the database level, each refused, recorded or detected
  (rolled back, so the rest of the run never sees them).

``fast`` thins the optional, repetitive events (fewer requests, fewer
reservations), never the money or the closes.
"""

from __future__ import annotations

import datetime

from django.db import transaction

from core.policy import SYSTEM
from core.scoping import system_access
from regression.simulation import world as world_mod
from regression.simulation.clock import local
from regression.simulation.engine import Event
from regression.simulation.fakes import Fakes


class Scenario:
    def __init__(self, options, *, log=print):
        self.o = options
        self.log = log
        self.fakes = Fakes()
        self.world = None
        # Problems injected on purpose: the invariants expect them.
        self.injected_funds: set[str] = set()
        self.injected_months: dict[str, str] = {}
        # D106: a re-typed duplicate invoice the anomaly checks must flag
        # (invoice id, the day it was entered).
        self.injected_duplicate: tuple[int, datetime.date] | None = None
        self.notes: dict = {}
        # The adversarial finance pack's attempts and their outcomes (adversarial.py).
        self.adversarial: list[dict] = []
        # Scenario packs (packs/): harder situations on top of this scenario.
        from regression.simulation.scenario.packs import Packs

        self.packs = Packs(self, getattr(options, "packs", ()))
        self.money_watch = None

    # --- helpers for the area modules ----------------------------------------------------------

    def ev(self, kind, day, hour, fn, *, minute=0, area="", staff=(), audit=True, probe=False):
        return Event(
            kind=kind,
            at=local(day, hour, minute),
            fn=fn,
            area=area or kind.split(".")[0],
            staff=tuple(u for u in staff if u is not None),
            audit=audit,
            expect_refusal=probe,
        )

    def today(self) -> datetime.date:
        from django.utils import timezone

        return timezone.localdate()

    def month_index(self, day: datetime.date) -> int:
        return (day.year - self.o.start.year) * 12 + day.month - self.o.start.month

    # --- the engine's interface ----------------------------------------------------------------

    def prepare(self, clock) -> None:
        """Seed the dataset on the first simulated day, cast the people, and
        put the fakes in place. Setting the community up is the first day's events."""
        from community import demo

        self.fakes.install()
        with system_access("simulation seed"):
            result = demo.seed(self.o.dataset)
            from core.models import DemoSeed

            DemoSeed.objects.create(dataset=self.o.dataset)
        self.log(f"seeded {self.o.dataset}: {result.summary[:120]}")
        if self.o.dataset == "blank":
            from regression.simulation.scenario import setup

            setup.blank_start(self)
        self.world = world_mod.build(self.o.seed)
        self.fakes.smtp2go.bouncing = {
            p.email.lower()
            for h in list(self.world.homes.values())[::15]
            for p in h.people
            if p.email
        }
        self.fakes.brevo.bouncing = self.fakes.smtp2go.bouncing
        from regression.simulation import invariants

        self.money_watch = invariants.MoneyAuditWatch()
        self.money_watch.start()
        self.log(
            f"cast: {len(self.world.homes)} homes, {len(self.world.board)} board, "
            f"{len(self.fakes.smtp2go.bouncing)} bouncing address(es)"
        )

    def events_for(self, day: datetime.date, rng) -> list[Event]:
        from regression.simulation.scenario import adversarial, money, people, setup

        self.world.refresh()
        out: list[Event] = []
        for area in (setup, money, people, adversarial):
            out.extend(area.plan(self, day, rng))
        if day != self.o.start:
            out.extend(self.packs.events_for(day, rng))
        return out

    # --- every month and at the end (D102 scenario packs) ------------------------------------

    def monthly_results(self, day: datetime.date, *, final: bool = False):
        """The month-end checks: money audited, a cross-owner sample, and each
        pack's own checks (``final`` at the end of the run)."""
        from regression.simulation import invariants

        out = invariants.run_monthly(day, self.money_watch, self.cross_owner_sample(day))
        out.extend(self.packs.checks(day, final=final))
        return out

    def cross_owner_sample(self, day: datetime.date) -> list:
        """Three owners (a different three each month), each against a home
        that is not theirs."""
        staff = set(self.world.board) | {self.world.manager, self.world.auditor}
        homes = [h for h in self.world.owner_homes() if h.owners and not staff & set(h.owners)]
        if len(homes) < 2:
            return []
        k = self.month_index(day)
        out = []
        for i in range(3):
            a = homes[(k * 7 + i * 13) % len(homes)]
            b = homes[(k * 7 + i * 13 + 5) % len(homes)]
            if a.lot_id != b.lot_id and not set(a.owners) & set(b.owners):
                out.append((a.owners[0], a.lot_id, b.lot_id))
        return out

    def end_of_day(self, day: datetime.date) -> None:
        from regression.simulation.clock import UTC

        before = datetime.datetime(day.year, day.month, day.day, tzinfo=UTC) - datetime.timedelta(
            days=1
        )
        self.fakes.smtp2go.prune(before)
        self.fakes.brevo.prune(before)

    def end_of_month(self, day: datetime.date) -> None:
        if self.injected_duplicate is None:
            self._inject_duplicate_invoice(day)

    def _inject_duplicate_invoice(self, day: datetime.date) -> None:
        """Enter an invoice a second time under a re-typed number (D106)."""
        from operations import services as ops
        from operations.models import Invoice

        staff = self.world.manager or (self.world.board[0] if self.world.board else None)
        first = Invoice.objects.exclude(state__in=["void", "rejected"]).order_by("-id").first()
        if staff is None or first is None:
            return
        with transaction.atomic():
            dup = ops.create_invoice(
                vendor=first.vendor,
                number=f"{first.number}A"[:60],
                invoice_date=first.invoice_date,
                amount_cents=first.amount_cents,
                category=first.category,
                description="Simulation: entered twice",
                actor=staff,
            )
        self.injected_duplicate = (dup.pk, day)

    def year_end_figures(self) -> dict:
        from regression.simulation.scenario import money

        try:
            with system_access("simulation year end"):
                return money.year_end_figures(self)
        except Exception as exc:
            return {"error": f"{type(exc).__name__}: {exc}"}


__all__ = ["SYSTEM", "Scenario"]
