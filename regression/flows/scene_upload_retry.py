"""Scene for the upload retry flow (upload_retry.flow.js): only a unique subject for the
owner's request; the request, the refused file, the retry and the manager's look all go
through the pages."""

from __future__ import annotations


def setup(scene) -> dict:
    from operations.models import OwnerRequest

    n = OwnerRequest.objects.filter(subject__contains="(walk").count() + 1
    return {"subject": f"Loose fence board on the trail (walk {n})"}
