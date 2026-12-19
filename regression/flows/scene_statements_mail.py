"""Scene for the paper statements flow (D201): the print-and-mail service on, PostGrid in test
mode (``regression/page_settings.py`` gives the demo site a fictional ``test_sk_`` key).

The demo site has no background worker: the send a board member presses is run here when the
flow asks (``python -m regression.flows.scene_statements_mail send <mailing id>``), the way the
worker would, with PostGrid replaced by the test suite's fake (``comms.tests.test_print_mail.
FakePostGrid``): no letter and no request leaves the machine. It prints the send's result.

Repeatable on the same data (catch-up #260): a test-mode send closes the month's batch as not
sent, so the flow prepares the month again; a batch an earlier try left with its send still
waiting for the worker cannot be set aside by hand, so setup finishes that send first.
"""

from __future__ import annotations

import json
import sys
import time

from regression.flows.scene_vendor_onboarding import worker_env


def setup(scene) -> dict:
    from comms import print_mail
    from core import features
    from core.policy import SYSTEM

    features.set_feature("print_mail_service", True, actor=SYSTEM)
    ready, why = print_mail.service_ready(enclosure=True)
    if not ready:
        raise RuntimeError(f"print and mail service not ready: {why}")
    if print_mail.provider() != "postgrid" or not print_mail.test_mode("postgrid"):
        raise RuntimeError("PostGrid in test mode is not the chosen service")
    from community.models import Ownership

    home = Ownership.objects.active().filter(person=scene.person("owner")).select_related("lot")
    lot = home.order_by("lot__number").first().lot
    _finish_earlier_try()
    _owes(lot)
    return {**worker_env(), "address": (lot.street_address or "").splitlines()[0]}


def _finish_earlier_try() -> None:
    """An earlier try of the flow (the walk retries a failed flow once) may have stopped after
    the board pressed Send and before the worker ran: run that send now, PostGrid faked, so the
    batch closes as not sent (test mode) and the month can be prepared again."""
    from comms import paper_statements, service_send

    period = paper_statements.current()
    batch = paper_statements.batch_for(period["key"]) if period else None
    if batch is not None and service_send.pending(batch) is not None:
        send(batch.pk)


def _owes(lot) -> None:
    """The batch holds only homes with a balance owed (owner 2026-12-07); the
    demo books pay most homes' assessments by check since 0.101.0, so give
    this home a small fictional charge when it owes nothing."""
    from django.utils import timezone

    from core.policy import SYSTEM
    from ledger import services as ledger
    from ledger.models import EntryKind

    if ledger.homes_owing({lot.pk}):
        return
    ledger.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=2500,
        description="Walk: paper statements flow (fictional demo charge)",
        posted_on=timezone.localdate(),
        actor=SYSTEM,
    )


def send(mailing_id: int) -> dict:
    """The worker's send of the mailing, PostGrid faked; its result and the letters accepted."""
    from comms import postgrid, service_send
    from comms.models import Mailing
    from comms.tests.test_print_mail import FakePostGrid
    from core.scoping import system_access

    fake = FakePostGrid(live=False)
    # The fake numbers its orders from 1 in each process; real PostGrid ids never repeat, so
    # each night's run starts past every id this demo database already holds.
    fake.n = int(time.time() * 10) % 10**9
    postgrid.transport = fake
    with system_access("flow: the worker's send"):
        mailing = Mailing.objects.get(pk=mailing_id)
    pending = service_send.pending(mailing)
    if pending is None:
        return {"state": "none", "letters": 0}
    result = service_send.run(pending.pk)
    return {"state": result.get("state", ""), "letters": len(fake.letters())}


if __name__ == "__main__":
    import django

    django.setup()
    if sys.argv[1:2] == ["send"]:
        print(json.dumps(send(int(sys.argv[2]))))
