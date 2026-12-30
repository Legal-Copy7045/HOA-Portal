"""Malware scans the worker retries (D57, documents/scan_queue.py)."""

from procrastinate.contrib.django import app

from core import schedule


@app.task(queue="maintenance")
def scan_file(kind: str, pk: int) -> str:
    """Scan one waiting file again (queued after an upload the scanner could
    not answer, or by System status "Scan waiting files now")."""
    from documents import scan_queue

    return scan_queue.rescan(kind, pk) or "not waiting"


@app.periodic(cron="*/10 * * * *")
@app.task(queue="maintenance", queueing_lock="scan_sweep")
def scan_sweep(timestamp: int) -> int:
    """Every 10 minutes: once the scanner answers, scan every file still waiting."""
    from documents import scan_queue

    return scan_queue.sweep()


@schedule.local("47 2 * * *")  # nightly, 02:47 community time
@app.task(queue="maintenance", queueing_lock="added_documents_purge")
def added_documents_purge(timestamp: int) -> int:
    """Delete files from Add a document that nobody filed within 7 days (D-ADD-DOC)."""
    from documents import add_document

    return add_document.purge()


# Renewals and records retention (D72).


@schedule.local("13 7 * * *")  # daily, 07:13 community time
@app.task(queue="email", queueing_lock="renewal_reminders")
def renewal_reminders(timestamp: int) -> int:
    """Email the board about renewals that crossed a reminder threshold."""
    from core import environment
    from core.features import enabled
    from documents import renewals

    if environment.paused("renewal_reminders"):  # the test box (D132)
        return 0
    if not enabled("renewals"):
        return 0
    return renewals.send_reminders()


@schedule.local("23 3 * * *")  # nightly, 03:23 community time
@app.task(queue="maintenance", queueing_lock="records_retention_scan")
def records_retention_scan(timestamp: int) -> int:
    """List files past their retention period (never removes one by itself)."""
    from core.features import enabled
    from documents import retention

    if not enabled("records_retention"):
        return 0
    return retention.scan().due


# Electronic signatures (D121).


@schedule.local("41 8 * * *")  # daily, 08:41 community time
@app.task(queue="email", queueing_lock="esign_daily")
def esign_daily(timestamp: int) -> int:
    """Remind signers who have not signed, send newly seated board members
    their standing acknowledgements, and complete any fully signed envelope
    whose completion did not run. Signings that ended with a Signing Details
    sheet they don't need get their copy without it (D-SIGNING-DETAILS)."""
    from core.features import enabled
    from documents import esign, esign_place

    esign_place.purge()  # also while the feature is off
    if not enabled("esign"):
        return 0
    from core import environment, restored
    from core.failed_work import run_all

    jobs = [esign.complete_due]
    if not environment.paused("esign_daily"):  # the test box, or after a restore: no emails
        jobs += [esign.standing_sweep, esign.send_reminders]
    if not restored.holding():  # the restored records may miss a letter that was sent
        jobs.append(esign.leave_out_sheets)  # last: it reads files, and nobody waits for it
    return sum(run_all(tuple(jobs)))


@app.task(queue="default")
def draw_signing_page(page_id: int) -> str:
    """Draw one page of a PDF for the page where signatures are placed
    (D-ESIGN-PLACE). Someone is waiting for it."""
    from documents import esign_place

    return esign_place.draw(page_id)
