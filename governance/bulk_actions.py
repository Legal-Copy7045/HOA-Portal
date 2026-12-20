"""Bulk actions of governance (D203, core/bulk.py): low-risk items only."""

from __future__ import annotations

from core import bulk


def _resolutions(actor):
    from governance import services

    return services.visible_resolutions(actor)


def _read(resolution, actor, request):
    """The single "Clear the new badge" (``mark_resolution_read``): this login only."""
    from governance import services

    services.mark_resolution_read(resolution, actor, request=request)


bulk.register(
    bulk.Action(
        key="resolutions.read",
        permission="resolution.view",
        service="governance.services.mark_resolution_read",
        verb="Mark",
        noun=("resolution read", "resolutions read"),
        what=(
            "Clears the New badge on each, for your login only. Nothing about the "
            "resolution changes."
        ),
        page="resolutions",
        targets=_resolutions,
        handler=_read,
        label=lambda r: r.title,
    )
)
