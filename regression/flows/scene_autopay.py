"""Scene for the autopay flow (autopay.flow.js, 0.98.0): an owner off the board with monthly
automatic payments by card and special assessment installments still to pay.

A demo has no Stripe, so the scene turns on the board's two switches (Online payments,
Automatic payments; the walk's server counts Stripe as set up with a made-up test key and
makes no Stripe call, regression/fake_services.py) and records the enrolment the return from
Stripe's page would record (``payments.autopay._enrol``, the card's display details only), as
the persona suite does. Every step of the flow goes through the pages."""

from __future__ import annotations

import datetime


def setup(scene) -> dict:
    from django.utils import timezone

    from community.models import Account, Ownership
    from core import features
    from payments import autopay
    from payments.models import AutopaySetup, SetupState

    for key in ("online_payments", "autopay"):
        features.set_feature(key, True, actor=scene.person("president").user)
    for key in ("owner2", "owner3", "owner4", "owner"):
        person = scene.person(key)
        row = Ownership.objects.active().filter(person=person).select_related("lot").first()
        account = row and Account.objects.filter(lot=row.lot, closed_on__isnull=True).first()
        if account is None or not autopay.installments_owed(account):
            continue
        if autopay.state(account.pk).status != "off":
            continue
        setup = AutopaySetup.objects.create(
            nonce=f"walk-autopay-{row.lot.pk}-{timezone.now().timestamp():.0f}",
            lot=row.lot,
            account=account,
            person=person,
            user=person.user,
            method_type="card",
            customer_id=f"cus_walk{row.lot.pk}",
            livemode=False,
            state=SetupState.OPEN,
            expires_at=timezone.now() + datetime.timedelta(hours=1),
        )
        autopay._enrol(
            setup,
            {
                "payment_method_id": f"pm_walk{row.lot.pk}",
                "method_type": "card",
                "funding": "debit",
                "brand": "visa",
                "last4": "4242",
            },
        )
        other = "owner3" if key != "owner3" else "owner4"
        return {"payer": key, "lot": row.lot.pk, "other": other}
    return {"skip": "no owner off the board owes special assessment installments"}
