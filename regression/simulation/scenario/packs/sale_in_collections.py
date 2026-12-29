"""Pack: an owner in collections sells.

The owner stops paying; the board opens a collection case and sends the
first two notices; the seller asks for a resale certificate, which states
the balance; at settlement the title company pays the stated figure (what
was charged since, the certificate fee and the month's dues, stays with the
seller); the home is transferred; the board closes the seller's case, as the
portal asks. Probes: a payment plan or a letter from the seller's case after
the sale must be refused.

Checks: the certificate states the balance; the seller's account closes on
the transfer date and the buyer's opens on it, with nothing of the seller's
on it; collections stop for the buyer (no letter, case, late fee, interest
or cost for the buyer's account, no letter due that would go to the buyer);
nothing of the seller's is on the buyer's pages.
"""

from __future__ import annotations

import datetime

from django.utils import timezone

from core.scoping import system_access
from regression.simulation.scenario.money import SKIP, _client, _lot
from regression.simulation.scenario.packs import day_of

NAME = "sale_in_collections"
TITLE = "Sale mid-collection"
PREFERRED = 7
SPAN = 5


def plan(sc, st, day, rng):
    ev = sc.ev
    out = []
    if day_of(st, sc, day, 0, 2):
        out.append(ev("stop_paying", day, 9, _stop(sc, st), audit=False))
    if day_of(st, sc, day, 2, 12):
        out.append(ev("case_opened", day, 13, _open_case(sc, st), area="money"))
    if day_of(st, sc, day, 2, 23):
        out.append(ev("second_notice", day, 13, _letter(sc, st), area="money"))
    if day_of(st, sc, day, 2, 24):
        out.append(ev("resale_requested", day, 18, _resale_request(sc, st)))
    if day_of(st, sc, day, 2, 27):
        out.append(ev("resale_issued", day, 10, _resale_issue(sc, st)))
    if day_of(st, sc, day, 3, 4):
        out.append(ev("title_payoff", day, 11, _payoff(sc, st)))
    if day_of(st, sc, day, 3, 5):
        out.append(ev("transfer", day, 10, _transfer(sc, st)))
    if day_of(st, sc, day, 3, 6):
        out.append(ev("probe_plan_from_sellers_case", day, 9, _probe_plan(sc, st), probe=True))
        out.append(
            ev("probe_letter_after_sale", day, 9, _probe_letter(sc, st), minute=10, probe=True)
        )
        out.append(ev("sellers_case_closed", day, 10, _close_case(sc, st)))
    return out


def _home(sc, st):
    return sc.world.homes[st.notes["lot"]]


def _case(sc, st):
    from ledger.models import CollectionCase

    with system_access("simulation lookup"):
        return CollectionCase.objects.get(pk=st.notes["case"])


def _stop(sc, st):
    def run():
        home = sc.packs.claim_home(("on_time",), offset=2)
        if home is None:
            raise RuntimeError("no home for the pack")
        home.profile = "pack"  # the base scenario no longer pays for it
        st.notes["lot"] = home.number
        st.notes["lot_id"] = home.lot_id
        return f"lot {home.number} stops paying"

    return run


def _open_case(sc, st):
    def run():
        from ledger import accounting
        from ledger import services as ledger

        lot = _lot(_home(sc, st))
        staff = sc.world.staff_for(lot)
        case = ledger.open_case(lot=lot, notes="Three months unpaid (simulation)", actor=staff)
        st.notes["case"] = case.pk
        accounting.generate_case_letter(case, actor=staff)
        return f"case {case.pk}, first notice"

    return run


def _letter(sc, st):
    def run():
        from ledger import accounting

        case = _case(sc, st)
        accounting.generate_case_letter(case, actor=sc.world.staff_for(case))
        return "second notice"

    return run


def _resale_request(sc, st):
    def run():
        from ledger import services as ledger

        home = _home(sc, st)
        r = ledger.request_resale(
            lot=_lot(home),
            requester_name="Example Title Co (sim)",
            requester_email="title@example.com",
            expected_settlement=timezone.localdate() + datetime.timedelta(days=10),
            actor=home.owners[0],
        )
        st.notes["resale"] = r.pk

    return run


def _resale_issue(sc, st):
    def run():
        from ledger import accounts
        from ledger import services as ledger
        from ledger.models import ResaleRequest

        with system_access("simulation lookup"):
            r = ResaleRequest.objects.get(pk=st.notes["resale"])
            stated = ledger.balance(r.lot_id, as_of=timezone.localdate(), account=accounts.CURRENT)
        staff = sc.world.staff_for(r, prefer_manager=True)
        ledger.RESALE.apply(r, "start", actor=staff)
        ledger.save_disclosures(r, "Open collection case (simulation).", actor=staff)
        from ledger import demo_resale  # 0.89.0 (D192): what Issue needs

        demo_resale.ready(sc.world.staff_for(r), r, preparer=staff)
        ledger.RESALE.apply(r, "issue", actor=sc.world.staff_for(r), note="Issued (simulation)")
        st.notes["stated"] = stated
        return f"certificate states {stated}"

    return run


def _payoff(sc, st):
    def run():
        from ledger import services as ledger

        lot = _lot(_home(sc, st))
        ref = f"TITLE-{st.notes['resale']:04d}"
        ledger.record_payment(
            lot=lot,
            amount_cents=st.notes["stated"],
            received_on=timezone.localdate(),
            reference=ref,
            actor=sc.world.staff_for(lot, prefer_manager=True),
        )
        st.notes["payoff_ref"] = ref
        return f"title company paid {st.notes['stated']}"

    return run


def _transfer(sc, st):
    def run():
        from community import services
        from ledger import accounts

        home = _home(sc, st)
        lot = _lot(home)
        today = timezone.localdate()
        with system_access("simulation lookup"):
            st.notes["seller_account"] = accounts.account_on(lot.pk, today)
        buyer = sc.world.new_person("Buyer")
        services.transfer_lot(
            lot, new_owners=[buyer], transfer_date=today, actor=sc.world.staff_for(lot)
        )
        st.notes["transfer_on"] = today.isoformat()
        st.notes["buyer_person"] = buyer.pk
        sc.world.sold.append((home.number, today.isoformat()))
        sc.world.refresh()
        home.profile = "on_time"  # the buyer pays by check, on time
        with system_access("simulation lookup"):
            st.notes["buyer_account"] = accounts.account_on(lot.pk, today)
        return f"lot {home.number} sold"

    return run


def _probe_plan(sc, st):
    def run():
        from ledger import payment_plans

        case = _case(sc, st)
        today = timezone.localdate()
        payment_plans.prepare(
            case,
            installments=[(today + datetime.timedelta(days=10), 1000)],
            start_on=today,
            note="After the sale (probe)",
            actor=sc.world.manager or sc.world.staff_for(case),
        )

    return run


def _probe_letter(sc, st):
    def run():
        from ledger import accounting

        case = _case(sc, st)
        accounting.generate_case_letter(case, actor=sc.world.staff_for(case))

    return run


def _close_case(sc, st):
    def run():
        from ledger import services as ledger

        case = _case(sc, st)
        if case.state == "closed":
            return SKIP
        ledger.COLLECTION.apply(
            case,
            "close",
            actor=sc.world.staff_for(case),
            note="Sold: the arrears stay with the former owners' account (simulation)",
        )

    return run


# --- checks --------------------------------------------------------------------------------


def checks(sc, st, today, final):
    out = {}
    n = st.notes
    if "stated" in n:
        out["certificate_states_balance"] = _certificate(n)
    if "transfer_on" in n:
        on = datetime.date.fromisoformat(n["transfer_on"])
        out["accounts_split_at_sale"] = _accounts(n, on)
        out["collections_stop_for_buyer"] = _collections(n, on)
        out["seller_hidden_from_buyer"] = _hidden(sc, n, on)
    if final and "transfer_on" not in n:
        out["sale_happened"] = ["the run ended before the sale"]
    return out


def _certificate(n) -> list[str]:
    from core.tests.pdftext import pdf_text
    from ledger import services as ledger
    from ledger.models import ResaleRequest

    r = ResaleRequest.objects.unscoped("simulation").get(pk=n["resale"])
    stored = ledger.issued_certificate(r)
    if stored is None:
        return [f"resale request #{r.pk}: no stored certificate"]
    with stored.file.open("rb") as fh:
        text = " ".join(pdf_text(fh.read()).split())
    # The certificate's own wording (0.89.0, B-6 and C-8): item 2 states the
    # assessments currently due, other charges due (fees, fines, interest) are
    # totalled beside it, the section 5313 surplus credit is in item 2 and any other
    # credit is named on the account statement.
    # Together they must come to the balance stated at issue.
    stated_total = _cents_in(text, r"selling unit owner: (\$[\d,]+\.\d\d|None)")
    other_total = _cents_in(
        text, r"\(not common expense or special assessments\): .*?; total (\$[\d,]+\.\d\d)"
    )
    surplus = _cents_in(text, r"section 5313: (\$[\d,]+\.\d\d|None)")
    credit = _cents_in(text, r"Account credit \(not a surplus fund credit\): (\$[\d,]+\.\d\d)")
    if stated_total is None:
        return [f"resale certificate {r.number_label} states no unpaid assessments line"]
    shown = stated_total + (other_total or 0) - (credit or 0) - (surplus or 0)
    if shown != n["stated"]:
        return [
            f"resale certificate {r.number_label} states {shown} cents due "
            f"(assessments {stated_total}, other {other_total or 0}, credit {credit or 0}, "
            f"surplus {surplus or 0}), "
            f"not the balance of {n['stated']} cents"
        ]
    return []


def _cents_in(text: str, pattern: str) -> int | None:
    """The first amount the pattern captures in ``text`` as cents ("None" is 0)."""
    import re

    m = re.search(pattern, text)
    if m is None:
        return None
    if m.group(1) == "None":
        return 0
    return int(m.group(1).replace("$", "").replace(",", "").replace(".", ""))


def _accounts(n, on) -> list[str]:
    from community.models import Account
    from ledger.models import LedgerEntry

    out = []
    accts = Account.objects.unscoped("simulation").in_bulk(
        [n["seller_account"], n["buyer_account"]]
    )
    seller, buyer = accts.get(n["seller_account"]), accts.get(n["buyer_account"])
    if seller is None or buyer is None or seller.pk == buyer.pk:
        return [f"lot {n['lot']}: the sale did not start a new account"]
    if seller.closed_on != on:
        out.append(f"seller account #{seller.pk} closed on {seller.closed_on}, not {on}")
    if buyer.opened_on != on:
        out.append(f"buyer account #{buyer.pk} opened on {buyer.opened_on}, not {on}")
    entries = LedgerEntry.objects.unscoped("simulation").filter(account_id=buyer.pk)
    early = entries.filter(posted_on__lt=on).count()
    if early:
        out.append(f"buyer account #{buyer.pk} holds {early} entries dated before the sale")
    seller_ids = set(
        LedgerEntry.objects.unscoped("simulation")
        .filter(account_id=seller.pk)
        .values_list("pk", flat=True)
    )
    moved = entries.filter(reverses_id__in=seller_ids).count()
    if moved:
        out.append(f"buyer account #{buyer.pk} reverses {moved} of the seller's entries")
    return out


def _collections(n, on) -> list[str]:
    from ledger import accounting, accounts
    from ledger.models import CollectionCase, CollectionLetter, LedgerEntry

    out = []
    lot_id = n["lot_id"]
    letters = CollectionLetter.objects.unscoped("simulation").filter(
        case__lot_id=lot_id, generated_on__gte=on
    )
    if letters.exists():
        out.append(f"lot {n['lot']}: {letters.count()} collection letter(s) after the sale")
    new_cases = CollectionCase.objects.unscoped("simulation").filter(
        lot_id=lot_id, opened_at__date__gte=on
    )
    if new_cases.exists():
        out.append(f"lot {n['lot']}: a collection case opened after the sale (buyer pays on time)")
    costs = LedgerEntry.objects.unscoped("simulation").filter(
        account_id=n["buyer_account"], kind__in=["late_fee", "interest", "legal_cost"]
    )
    if costs.exists():
        kinds = sorted(set(costs.values_list("kind", flat=True)))
        out.append(f"buyer account #{n['buyer_account']} charged {', '.join(kinds)}")
    for row in accounting.letters_due():
        case = row["case"]
        if case.lot_id != lot_id:
            continue
        if accounts.case_account_id(case) != accounts.current_account_id(lot_id):
            out.append(
                f"collection case #{case.pk} (the seller's) lists a {row['kind']} notice as due "
                "while the home belongs to the buyer"
            )
    return out


def _hidden(sc, n, on) -> list[str]:
    from django.urls import reverse

    from community.models import Account
    from core.scoping import own_records
    from core.tests.pdftext import pdf_text
    from ledger.models import PaymentPlan, ResaleRequest

    out = []
    home = sc.world.homes[n["lot"]]
    buyers = [u for u in home.owners if u.person.pk == n["buyer_person"]]
    if not buyers:
        return out  # sold on again: the buyer is a former owner now
    buyer = buyers[0]
    # The homeowner side only: a buyer elected to the board later sees every home's records there.
    if own_records(ResaleRequest.objects.for_user(buyer), buyer).filter(pk=n["resale"]).exists():
        out.append(f"buyer sees the seller's resale request #{n['resale']}")
    if (
        own_records(PaymentPlan.objects.for_user(buyer), buyer)
        .filter(account_id=n["seller_account"])
        .exists()
    ):
        out.append("buyer sees a payment plan of the seller's account")
    number = Account.objects.unscoped("simulation").get(pk=n["seller_account"]).number
    secrets = {"the seller's account number": number}
    if n.get("payoff_ref"):
        secrets["the settlement payment"] = n["payoff_ref"]
    from ledger.models import ResaleRequest

    resale = ResaleRequest.objects.unscoped("simulation").get(pk=n["resale"])
    secrets["the seller's certificate fee"] = f"Resale certificate {resale.number_label}"
    from regression.simulation.scenario.packs import as_viewer

    with as_viewer():
        c = _client(buyer)
        pages = {
            "My account": c.get(reverse("my_account")),
            "My home": c.get(reverse("my_lot")),
        }
        pdf = c.get(reverse("my_statement_pdf", args=[n["lot_id"]]))
    texts = {
        k: r.content.decode(errors="replace") for k, r in pages.items() if r.status_code == 200
    }
    for k, r in pages.items():
        if r.status_code != 200:
            out.append(f"buyer's {k} answered {r.status_code}")
    if pdf.status_code == 200:
        texts["the statement"] = pdf_text(pdf.content)
    for where, text in texts.items():
        for what, value in secrets.items():
            if value and value in text:
                out.append(f"buyer's {where} shows {what}")
    return out
