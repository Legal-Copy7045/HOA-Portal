"""Scene for the autopay flow (autopay.flow.js, 0.98.0): owner2 (an owner off the board) with monthly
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

    # The flow's last step switches back off what was off here (0.98.0 review,
    # info: they stayed on for the later flows and the dark pass).
    were_off = [k for k in ("online_payments", "autopay") if not features.enabled(k)]
    for key in ("online_payments", "autopay"):
        features.set_feature(key, True, actor=scene.person("president").user)
    person = scene.person("owner2")
    row = Ownership.objects.active().filter(person=person).select_related("lot").first()
    account = row and Account.objects.filter(lot=row.lot, closed_on__isnull=True).first()
    if account is None or not autopay.installments_owed(account):
        return {"skip": "owner2 owes no special assessment installment"}
    # The flow's "another owner" must own another home (owner2's co-owner may pay for it).
    if Ownership.objects.active().filter(person=scene.person("owner"), lot=row.lot).exists():
        return {"skip": "owner shares owner2's home"}
    status = autopay.state(account.pk)
    if status.installments:
        return {"skip": "owner2's autopay already includes special assessments"}
    if status.status == "off":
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
    return {"lot": row.lot.pk, "switch_off": were_off}
