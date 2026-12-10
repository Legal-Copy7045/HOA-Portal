"""Scene for the resale certificate flow (resale_cert.flow.js): the community is ready to issue
(the board's standing § 5407(a) answers, a policy in force and the governing documents, filled
only where missing with the demo's fictional answers, ``ledger.demo_resale``); the request
itself, its item 11 answer and the issue go through the pages."""

from __future__ import annotations


def setup(scene) -> dict:
    from ledger import demo_resale
    from ledger.models import ResaleRequest

    demo_resale.ready(scene.person("president").user)
    n = ResaleRequest.objects.filter(requester_name__contains="(walk").count() + 1
    return {"requester": f"Sam Seller (walk {n})", "email": f"agent.walk{n}@example.com"}
