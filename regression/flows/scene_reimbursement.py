"""Scene for the reimbursement flow (D77, D201): the features on and a receipt PDF."""

from __future__ import annotations

from regression.flows.scene_vendor_onboarding import pdf


def setup(scene) -> dict:
    from core import features
    from core.policy import SYSTEM

    for key in ("reimbursements", "vendor_checks"):
        if not features.enabled(key):
            features.set_feature(key, True, actor=SYSTEM)
    return {
        "receipt": pdf(
            "receipt-walk.pdf",
            [
                "Hillside Hardware (walk) - fictional receipt",
                "Pond aerator replacement pump",
                "Total paid: $612.40",
            ],
        )
    }
