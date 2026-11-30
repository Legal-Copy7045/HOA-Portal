"""Pack: noise from the bank and Stripe that reconciliation must catch.

Two homes pay online (one by bank, one by card). Just after a weekly payout
the card payment is disputed (Stripe takes the money and a fee) and the bank
payment is returned after it succeeded, which leaves Stripe's balance
negative: Stripe debits the bank (a negative payout). The bank shows a
deposit twice (a second row with its own id) and later posts its own
correction; a Stripe payout reaches the
bank short, and the bank corrects it days later (reversing the short line
and posting the full amount, dated the payout's arrival). The treasurer codes
the duplicate, the short line and their corrections as adjustments (net
zero); the board records the lost dispute by reversing the payment; both
homes then pay by check.

Checks: each piece of noise is flagged within a few days (the duplicate
row stays unmatched and is not coded by a rule; the return reverses the
payment and gives the board an item; the dispute gives the board an item;
the short payout fails the daily Stripe reconciliation); once corrected,
the payout is matched to a bank line of its own amount and every noisy line
is handled; nothing of the noise touches another home's account.
"""

from __future__ import annotations

import datetime

from django.utils import timezone

from core.scoping import system_access
from regression.simulation.scenario.money import SKIP, _client, _lot, _to_stripe, due_now
from regression.simulation.scenario.packs import day_of

NAME = "bank_noise"
TITLE = "Bank and Stripe noise"
PREFERRED = 13
SPAN = 2
D = datetime.timedelta
SHORT = 250
DISPUTE_FEE = 1500
# The bank corrects the short payout after the daily reconciliation has had
# time to judge it (it judges a payout once the feed reaches three days past
# its arrival, and a quiet week may have no lines).
CORRECTION_DAYS = 9


def plan(sc, st, day, rng):
    ev = sc.ev
    out = []
    steps = [
        (0, 2, "homes_chosen", _choose, 9, {"audit": False}),
        (0, 3, "online_payments", _pay, 19, {}),
        (0, 12, "deposit_shown_twice", _duplicate, 7, {"audit": False}),
        (0, 14, "next_payout_short", _short, 7, {"audit": False}),
        (0, 15, "bank_corrects_duplicate", _dup_correction, 7, {"audit": False}),
        (0, 17, "duplicate_coded", _code_duplicate, 16, {}),
        (0, 20, "dispute_lost_recorded", _dispute_lost, 18, {}),
        (0, 22, "homes_pay_by_check", _checks, 10, {}),
    ]
    for m, d, kind, fn, hour, kw in steps:
        if day_of(st, sc, day, m, d):
            out.append(ev(kind, day, hour, fn(sc, st), area="bank", **kw))
    # The first Monday from the 9th, just after the week's payout: the card
    # payment is disputed and the bank payment returned, which leaves Stripe's
    # balance negative, so Stripe debits the bank (a negative payout).
    if (
        st.month(sc, day) == 0
        and day.day >= 9
        and day.weekday() == 0
        and "dispute_on" not in st.notes
    ):
        out.append(
            ev("card_disputed", day, 9, _dispute(sc, st), minute=30, area="bank", audit=False)
        )
        out.append(
            ev(
                "bank_payment_returned",
                day,
                9,
                _return(sc, st),
                minute=40,
                area="bank",
                audit=False,
            )
        )
        out.append(ev("stripe_debits_bank", day, 10, _debit(sc, st), area="bank", audit=False))
    short = sc.notes.get("short_payout")
    corrected = st.notes.get("payout_corrected")
    if (
        short
        and not corrected
        and day >= datetime.date.fromisoformat(short["on"]) + D(days=CORRECTION_DAYS)
    ):
        out.append(ev("bank_corrects_payout", day, 7, _payout_correction(sc, st), audit=False))
    coded = st.notes.get("payout_lines_coded")
    if corrected and not coded and day >= datetime.date.fromisoformat(corrected) + D(days=2):
        out.append(ev("short_lines_coded", day, 16, _code_short(sc, st), area="bank"))
    return out


def _choose(sc, st):
    def run():
        homes = [sc.packs.claim_home(("online", "on_time"), offset=1) for _ in range(2)]
        homes = [h for h in homes if h is not None]
        for h in homes:
            h.profile = "pack"
        st.notes["homes"] = [h.number for h in homes]
        return f"lots {st.notes['homes']}"

    return run


def _pay_online(sc, home, bank: bool):
    from django.urls import reverse

    from ledger import accounts, allocation
    from payments.models import PendingCheckout

    with system_access("simulation lookup"):
        charges = [
            str(ch.entry.pk)
            for ch in allocation.open_charges(home.lot_id, account=accounts.CURRENT)
        ]
    if not charges:
        return None
    c = _client(home.owners[0])
    resp = c.post(
        reverse("pay_checkout", args=[home.lot_id]),
        {"method": "bank" if bank else "credit", "charge": charges},
    )
    if not _to_stripe(resp):
        raise RuntimeError(f"pay_checkout answered {resp.status_code}")
    with system_access("simulation lookup"):
        checkout = PendingCheckout.objects.latest("id")
    pi, ch = sc.fakes.stripe.pay(checkout.session_id, bank=bank, funding="credit")
    back = c.get(reverse("pay_return", args=[checkout.pk]), {"session_id": checkout.session_id})
    if back.status_code not in (200, 302):
        raise RuntimeError(f"pay_return answered {back.status_code}")
    return {"pi": pi, "ch": ch, "amount": sc.fakes.stripe.charges[ch]["amount"]}


def _pay(sc, st):
    def run():
        homes = [sc.world.homes[n] for n in st.notes.get("homes", [])]
        if len(homes) < 2:
            return SKIP
        st.notes["bank"] = _pay_online(sc, homes[0], bank=True)
        st.notes["card"] = _pay_online(sc, homes[1], bank=False)
        if not st.notes["bank"] or not st.notes["card"]:
            raise RuntimeError("nothing open to pay online")
        return "bank and card payments"

    return run


def _bt(fake, kind, source, amount, fee=0):
    fake.balance.append(
        {
            "id": fake._id("txn"),
            "type": kind,
            "source": source,
            "amount": amount,
            "fee": fee,
            "net": amount - fee,
            "created": int(timezone.now().timestamp()),
            "livemode": False,
        }
    )


def _dispute(sc, st):
    def run():
        card = st.notes["card"]
        fake = sc.fakes.stripe
        dp = fake._id("dp")
        fake.disputes[card["ch"]] = [{"id": dp, "amount": card["amount"]}]
        _bt(fake, "adjustment", dp, -card["amount"], DISPUTE_FEE)
        st.notes["dispute_on"] = timezone.localdate().isoformat()
        return f"dispute of {card['amount']}"

    return run


def _return(sc, st):
    def run():
        b = st.notes["bank"]
        fake = sc.fakes.stripe
        fake.charges[b["ch"]]["status"] = "failed"
        _bt(fake, "payment_failure_refund", b["ch"], -b["amount"])
        st.notes["return_on"] = timezone.localdate().isoformat()
        return f"return of {b['amount']}"

    return run


def _debit(sc, st):
    def run():
        po, net = sc.fakes.stripe.payout_pending()
        if po is None or net == 0:
            return SKIP
        bank = sc.fakes.bank
        bank.post(bank.operating, timezone.localdate(), net, "STRIPE TRANSFER", "transfer")
        if net < 0:
            st.notes["negative_payout"] = {"payout": po, "net": net}
        return f"Stripe payout of {net}" + (" (a debit)" if net < 0 else "")

    return run


def _duplicate(sc, st):
    def run():
        bank = sc.fakes.bank
        deposits = [x for x in bank.operating.lines if x.kind == "deposit" and x.amount_cents > 0]
        if not deposits:
            return SKIP
        src = deposits[-1]
        dup = bank.post(bank.operating, src.posted_on, src.amount_cents, src.description, "dup")
        st.notes["duplicate"] = {
            "bank_id": dup.bank_id,
            "of": src.bank_id,
            "amount": src.amount_cents,
            "on": timezone.localdate().isoformat(),
        }
        return f"deposit of {src.amount_cents} shown twice"

    return run


def _short(sc, st):
    def run():
        sc.notes["payout_short"] = SHORT
        return "the next payout arrives short"

    return run


def _dup_correction(sc, st):
    def run():
        dup = st.notes.get("duplicate")
        if not dup:
            return SKIP
        bank = sc.fakes.bank
        line = bank.post(
            bank.operating,
            timezone.localdate(),
            -dup["amount"],
            "CORRECTION DUPLICATE POSTING SIM",
            "correction",
        )
        dup["correction"] = line.bank_id
        return "bank reverses the duplicate"

    return run


def _lines(bank_ids):
    from ledger.models import BankTransaction

    with system_access("simulation lookup"):
        ids = [b for b in bank_ids if b]
        # The feed stores SimpleFIN's ids with its source prefix ("sfin:").
        rows = BankTransaction.objects.filter(bank_id__in=ids + [f"sfin:{b}" for b in ids])
        return list(rows)


def _code(sc, bank_ids, memo):
    from ledger.books import coding, funds

    actor = sc.world.board[1] if len(sc.world.board) > 1 else sc.world.board[0]
    with system_access("simulation lookup"):
        open_ids = {x.pk for x in coding.unhandled_lines()}
    cats = {c.key: c for c in funds.active_categories()}
    done = 0
    for line in _lines(bank_ids):
        if line.pk in open_ids:
            coding.code_line(line, cats["adjustments"], actor=actor, memo=memo)
            done += 1
    return done


def _code_duplicate(sc, st):
    def run():
        dup = st.notes.get("duplicate")
        if not dup or "correction" not in dup:
            return SKIP
        n = _code(
            sc, [dup["bank_id"], dup["correction"]], "Bank posted a deposit twice (simulation)"
        )
        dup["coded"] = n
        return f"{n} line(s) coded" if n else SKIP

    return run


def _payout_correction(sc, st):
    def run():
        short = sc.notes["short_payout"]
        bank = sc.fakes.bank
        today = timezone.localdate()
        arrival = datetime.date.fromisoformat(short["on"])
        rev = bank.post(
            bank.operating,
            today,
            -(short["net"] - short["short"]),
            "CORRECTION STRIPE TRANSFER SIM",
            "correction",
        )
        full = bank.post(bank.operating, arrival, short["net"], "STRIPE TRANSFER", "transfer")
        st.notes.update(
            payout_corrected=today.isoformat(),
            short_lines=[short["line"], rev.bank_id],
            full_line=full.bank_id,
        )
        return "bank corrects the short payout"

    return run


def _code_short(sc, st):
    def run():
        n = _code(
            sc, st.notes["short_lines"], "Stripe payout posted short by the bank (simulation)"
        )
        st.notes["payout_lines_coded"] = True
        return f"{n} line(s) coded" if n else SKIP

    return run


def _payment_entry(pi):
    from payments.models import StripePayment

    with system_access("simulation lookup"):
        p = StripePayment.objects.filter(payment_intent_id=pi).select_related("entry").first()
    return p.entry if p else None


def _dispute_lost(sc, st):
    def run():
        from ledger import services as ledger
        from ledger.models import LedgerEntry

        entry = _payment_entry(st.notes["card"]["pi"])
        if entry is None:
            raise RuntimeError("the disputed payment is not recorded")
        with system_access("simulation lookup"):
            if LedgerEntry.objects.filter(reverses=entry).exists():
                return SKIP
        actor = sc.world.staff_for(entry, not_users={sc.world.manager})
        ledger.reverse_entry(
            entry, reason="Card payment disputed and lost (simulation)", actor=actor
        )
        return "dispute recorded"

    return run


def _checks(sc, st):
    def run():
        from ledger import services as ledger

        today = timezone.localdate()
        paid = 0
        for n in st.notes.get("homes", []):
            home = sc.world.homes[n]
            owed = due_now(home, today)
            if owed > 0:
                lot = _lot(home)
                ledger.record_payment(
                    lot=lot,
                    amount_cents=owed,
                    received_on=today,
                    reference=f"NOISE-{n}-{today:%m%d}",
                    actor=sc.world.staff_for(lot, prefer_manager=True),
                )
                paid += 1
            home.profile = "on_time"
        return f"{paid} check(s)" if paid else SKIP

    return run


# --- checks --------------------------------------------------------------------------------


def _past(n, key, days, today) -> bool:
    return key in n and today >= datetime.date.fromisoformat(
        n[key] if isinstance(n[key], str) else n[key]["on"]
    ) + D(days=days)


def checks(sc, st, today, final):
    n = st.notes
    out = {}
    if _past(n, "return_on", 3, today):
        out["returned_payment_flagged"] = _returned(n)
    if _past(n, "dispute_on", 3, today):
        out["dispute_flagged"] = _disputed(n)
    if _past(n, "duplicate", 2, today):
        out["duplicate_row_flagged"] = _duplicate_ok(n)
    short = sc.notes.get("short_payout")
    if short and today >= datetime.date.fromisoformat(short["on"]) + D(days=CORRECTION_DAYS):
        out["short_payout_flagged"] = _short_flagged(short)
    out["negative_payout_found_in_bank"] = _negative_payouts(today)
    if n.get("payout_lines_coded") and today >= datetime.date.fromisoformat(
        n["payout_corrected"]
    ) + D(days=3):
        out["payout_matched_after_correction"] = _payout_matched(short, n)
    if final:
        out["noise_all_happened"] = [
            f"{what} never happened"
            for what, key in (
                ("the negative payout (Stripe debiting the bank)", "negative_payout"),
                ("the return", "return_on"),
                ("the dispute", "dispute_on"),
                ("the duplicate row", "duplicate"),
                ("the payout correction", "payout_corrected"),
            )
            if key not in n
        ]
    return out


def _alerts(kind):
    from payments.models import PaymentAlert

    return PaymentAlert.objects.filter(kind=kind)


def _returned(n) -> list[str]:
    from ledger.models import LedgerEntry

    out = []
    entry = _payment_entry(n["bank"]["pi"])
    if entry is None:
        return ["the returned bank payment was never recorded"]
    if not LedgerEntry.objects.unscoped("simulation").filter(reverses=entry).exists():
        out.append(f"payment #{entry.pk} returned at Stripe but not reversed")
    if not _alerts("returned").filter(lot_id=entry.lot_id).exists():
        out.append(f"no board item for the returned payment #{entry.pk}")
    return out


def _disputed(n) -> list[str]:
    entry = _payment_entry(n["card"]["pi"])
    if entry is None:
        return ["the disputed card payment was never recorded"]
    if not _alerts("dispute").filter(lot_id=entry.lot_id).exists():
        return [f"no board item for the dispute on payment #{entry.pk}"]
    return []


def _duplicate_ok(n) -> list[str]:
    from ledger.bankfeeds.matching import active_matches
    from ledger.books import coding

    dup = n["duplicate"]
    lines = {
        x.bank_id.removeprefix("sfin:"): x for x in _lines([dup["bank_id"], dup.get("correction")])
    }
    row = lines.get(dup["bank_id"])
    if row is None:
        return ["the duplicate row never reached the bank feed"]
    out = []
    matched = set(active_matches().values_list("transaction_id", flat=True))
    if row.pk in matched:
        out.append(f"bank line #{row.pk} (a duplicate) was matched to a deposit")
    from ledger.books.models import GLEntry

    auto = GLEntry.objects.filter(transaction_id=row.pk, rule__isnull=False).exists()
    if auto:
        out.append(f"bank line #{row.pk} (a duplicate) was coded by a rule")
    if dup.get("coded") is not None:
        handled = coding.handled_line_ids()
        for x in lines.values():
            if x.pk not in handled:
                out.append(f"bank line #{x.pk} still unhandled after coding")
    return out


def _short_flagged(short) -> list[str]:
    from payments.models import StripePayout, StripeReconciliation

    po = StripePayout.objects.filter(payout_id=short["payout"]).first()
    if po is None:
        return [f"payout {short['payout']} never synced"]
    on = datetime.date.fromisoformat(short["on"])
    for run in StripeReconciliation.objects.filter(ran_at__date__gte=on):
        if any(
            p.get("code") == "payout_not_in_bank" and p.get("id") == po.payout_id
            for p in run.problems or []
        ):
            return []
    return [f"payout #{po.pk} reached the bank short and no reconciliation flagged it"]


def _payout_matched(short, n) -> list[str]:
    from ledger.bankfeeds.matching import active_matches
    from ledger.books import coding
    from payments.models import StripePayout

    po = StripePayout.objects.filter(payout_id=short["payout"]).first()
    out = []
    full = _lines([n["full_line"]])
    m = active_matches().filter(kind="payout", object_id=po.pk).first() if po else None
    if m is None:
        out.append(f"payout #{po.pk if po else '?'} not matched after the bank's correction")
    elif full and m.transaction_id != full[0].pk:
        out.append(f"payout #{po.pk} matched to another line than the corrected one")
    handled = coding.handled_line_ids()
    for x in _lines(n["short_lines"]):
        if x.pk not in handled:
            out.append(f"bank line #{x.pk} of the short payout still unhandled")
    return out


def _negative_payouts(today) -> list[str]:
    """A negative payout (Stripe debits the bank when disputes and returns
    exceed the payments) is matched to the bank's debit of its amount; once
    it is, the daily reconciliation must stop reporting it missing."""
    from ledger.bankfeeds.matching import active_matches
    from payments.models import StripePayout, StripeReconciliation

    out = []
    latest = StripeReconciliation.objects.order_by("-ran_at", "-id").first()
    flagged = {
        p.get("id")
        for p in (latest.problems if latest else [])
        if p.get("code") == "payout_not_in_bank"
    }
    matched = set(active_matches().filter(kind="payout").values_list("object_id", flat=True))
    for po in StripePayout.objects.filter(amount_cents__lt=0, status="paid"):
        if po.arrival_date + D(days=5) > today:
            continue
        if po.pk in matched and po.payout_id in flagged:
            out.append(
                f"payout #{po.pk} of {po.amount_cents} cents is matched to the bank's debit, "
                "yet the daily Stripe reconciliation still reports it missing from the bank"
            )
        elif po.pk not in matched:
            out.append(f"payout #{po.pk} of {po.amount_cents} cents not matched to a bank line")
    return out
