"""Ledger work that runs on the worker with a progress panel
(core/background.py, owner 2026-12-04)."""

from __future__ import annotations

from core import background


@background.register(
    "ledger.budget_notice",
    label="Sending the budget notice",
    permission="budget.manage",
    waiting_for="the email service",
)
def budget_notice(run, progress):
    from ledger import services
    from ledger.models import Budget

    budget = Budget.objects.filter(pk=run.params.get("budget_id")).first()
    if budget is None:
        raise background.RunError("The budget is no longer there.")
    try:
        result = services.send_budget_notice(
            budget,
            stage=run.params.get("stage", ""),
            actor=run.requested_by,
            progress=progress,
            skip=run.done,
        )
    except services.LedgerError as exc:
        raise background.RunError(str(exc)) from exc
    words = f"Notice emailed to {result['emailed']} address(es)."
    if result["paper"]:
        words += f" {len(result['paper'])} owner(s) need a paper copy of this notice."
    return words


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

    from django.urls import reverse

    from core.models import BackgroundRun
    from ledger import opening_statements as opening

    day = datetime.date.fromisoformat(run.params["day"])
    if "send_ids" not in run.params:
        progress(step="Saving who gets a statement…")
        try:
            counts = opening.send(
                day=day,
                expect=run.params.get("expect", ""),
                actor=run.requested_by,
                on_worker=True,
            )
        except opening.OpeningStatementError as exc:
            raise background.RunError(str(exc)) from exc
        run.params = {
            **run.params,
            "send_ids": counts.pop("send_ids"),
            "counts": {k: v for k, v in counts.items() if isinstance(v, int) or v is None},
        }
        BackgroundRun.objects.filter(pk=run.pk).update(params=run.params)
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


@background.register(
    "ledger.special_assessment_notice",
    label="Sending the special assessment notice",
    permission="special_assessment.levy",
    waiting_for="the email service",
)
def special_assessment_notice(run, progress):
    """The notice recorded once (append-only), then the emails with progress,
    resuming where a restart stopped."""
    from core.models import BackgroundRun
    from ledger import special_assessments as sa_service
    from ledger.models_finance_gaps import SpecialAssessment, SpecialAssessmentNotice

    sa = SpecialAssessment.objects.filter(pk=run.params.get("assessment_id")).first()
    if sa is None:
        raise background.RunError("The special assessment is no longer there.")
    if not run.params.get("recorded"):
        # A worker that died after the notice was committed but before the run
        # saved "recorded": this run's own notice (made since the run was
        # queued) is taken as recorded and its emails go out once, as on any
        # resume. A notice from before this run still refuses (already sent).
        notice = (
            SpecialAssessmentNotice.objects.filter(assessment=sa, created_at__gte=run.created_at)
            .order_by("pk")
            .first()
        )
        if notice is not None:
            result = {"paper": notice.paper, "mailing_id": notice.mailing_id}
        else:
            try:
                result = sa_service.send_notice(sa, actor=run.requested_by, on_worker=True)
            except sa_service.SpecialAssessmentError as exc:
                raise background.RunError(str(exc)) from exc
        run.params = {
            **run.params,
            "recorded": True,
            "paper": result["paper"],
            "mailing_id": result["mailing_id"],
        }
        BackgroundRun.objects.filter(pk=run.pk).update(params=run.params)
    sent = sa_service.deliver_notice(sa, progress=progress, skip=run.done)
    words = f"Notice emailed to {sent} address(es)."
    if run.params.get("mailing_id"):
        # B082: the paper copy is prepared with the notice, not only counted.
        words += (
            f" A paper copy for {run.params['paper']} owner(s) is waiting on Paper mail to "
            "print and mail."
        )
    return words
