"""Ledger work that runs on the worker with a progress panel
(core/background.py, owner 2026-12-04)."""

from __future__ import annotations

from core import background


@background.register(
    "ledger.opening_statements",
    label="Sending the opening statements",
    permission="statements.opening_send",
    waiting_for="the email service",
)
def opening_statements_send(run, progress):
    """First the records, all or nothing (once); then each home's statement
    made and emailed with progress, resuming where a restart stopped."""
    import datetime

    from django.db import transaction
    from django.urls import reverse

    from core.models import BackgroundRun
    from ledger import opening_statements as opening

    day = datetime.date.fromisoformat(run.params["day"])
    if "send_ids" not in run.params:
        progress(step="Saving who gets a statement…")
        try:
            # The records and the list of them together: a restart in between
            # would leave statements recorded as sent that never left.
            with transaction.atomic():
                counts = opening.send(
                    day=day,
                    expect=run.params.get("expect", ""),
                    actor=run.requested_by,
                    on_worker=True,
                )
                params = {
                    **run.params,
                    "send_ids": counts.pop("send_ids"),
                    "counts": {k: v for k, v in counts.items() if isinstance(v, int) or v is None},
                }
                BackgroundRun.objects.filter(pk=run.pk).update(params=params)
        except opening.OpeningStatementError as exc:
            raise background.RunError(str(exc)) from exc
        run.params = params
    opening.email_sends(run.params["send_ids"], day, progress=progress, skip=run.done)
    counts = run.params.get("counts", {})
    words = (
        f"Opening statements sent for {counts.get('accounts', 0)} account(s): "
        f"{counts.get('emails', 0)} email(s) and {counts.get('letters', 0)} paper letter(s)"
        + (" (print them on Paper mail)." if counts.get("letters") else ".")
    )
    url = (
        reverse("paper_mail_detail", args=[counts["mailing_id"]])
        if counts.get("mailing_id")
        else ""
    )
    return words, url


@background.register(
    "ledger.bank_statement_read",
    label="Reading the PDF statement",
    permission="bank_feed.import",
    waiting_for="Gemini",
)
def bank_statement_read(run, progress):
    from django.urls import reverse

    from ledger.bankfeeds import imports
    from ledger.bankfeeds.models import StatementImport
    from ledger.bankfeeds.services import BankFeedError

    imp = StatementImport.objects.filter(pk=run.params.get("import_id")).first()
    if imp is None:
        raise background.RunError("The statement import is no longer there.")
    progress.waiting("Gemini")
    try:
        words = imports.read_on_worker(imp, actor=run.requested_by)
    except BankFeedError as exc:
        raise background.RunError(
            f"{exc} The upload was set aside; upload the statement again."
        ) from exc
    return words, reverse("bank_import_review", args=[imp.pk])


@background.register(
    "ledger.year_end_package",
    label="Building the year-end package",
    permission="books.package",
    resumable=False,  # a restart part way: the person presses again
)
def year_end_package(run, progress):
    from ledger.books import package

    try:
        pkg = package.build(
            int(run.params["fiscal_year"]), actor=run.requested_by, progress=progress
        )
    except package.PackageError as exc:
        raise background.RunError(str(exc)) from exc
    from django.urls import reverse

    return (
        f"Package built: {pkg.file_count} files.",
        reverse("year_end_package") + f"?id={pkg.pk}",
    )
