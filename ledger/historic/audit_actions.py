"""Audit actions of the historic data import (D129) and finance insights
(D130), registered when the ledger app loads. Ids, counts, months, file
names of the format and short codes only: never a description, an amount
label or anything from the package's text columns."""

from audit.actions import _spec, register

SPECS = [
    _spec(
        "historic.uploaded",
        "Historic data package uploaded",
        "upload_id",
        "kind",
        "scan",
        "size",
        "period_start",
        "period_end",
        "rows",
    ),
    _spec("historic.upload_refused", "Historic data package refused", "reason", "kind"),
    _spec("historic.rescanned", "Historic data package scanned again", "upload_id", "scan"),
    _spec("historic.file_downloaded", "Historic data package downloaded", "upload_id", "kind"),
    _spec("historic.template_downloaded", "Historic data template downloaded", "format"),
    _spec("historic.mapped", "Historic category mapped to the chart", "side", "changed"),
    _spec(
        "historic.imported",
        "Historic data imported",
        "batch_id",
        "upload_id",
        "new",
        "skipped",
        "corrections",
        "pending",
        "not_in_export",
        "period_start",
        "period_end",
        "basis",
        "differ_before",
        "differ_after",
        "noted",
    ),
    _spec(
        "historic.differences_noted",
        "Historic month-end differences noted",
        "upload_id",
        "count",
        "rounding",
    ),
    _spec(
        "historic.correction_accepted",
        "Historic data correction accepted",
        "correction_id",
        "file",
        "version",
    ),
    _spec(
        "historic.correction_rejected", "Historic data correction rejected", "correction_id", "file"
    ),
    _spec("insights.account_flagged", "Income account marked one-off or regular", "one_off"),
]


def register_all() -> None:
    for spec in SPECS:
        register(spec)
