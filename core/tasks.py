"""Core background jobs: the worker's heartbeat and the health alerts."""

from django.utils import timezone
from procrastinate.contrib.django import app

from core import restart_window, schedule


@app.periodic(cron="*/5 * * * *")
@app.task(queue="maintenance", queueing_lock="worker_heartbeat")
def worker_heartbeat(timestamp: int) -> None:
    from core.models import Heartbeat

    Heartbeat.objects.update_or_create(name="worker", defaults={"at": timezone.now()})
    # The scheduler reads the daily jobs' clock times in the community's zone (0.48.0), as
    # a sysadmin set them on Scheduled jobs (D-JOB-TIMES): a change reaches it here.
    schedule.apply()
    restart_window.keep_zone()
    # The outside heartbeat (0.119.0): a monitor alerts when these pings stop.
    from core import heartbeat_ping

    heartbeat_ping.ping()


@app.periodic(cron="*/5 * * * *")
@app.task(queue="maintenance", queueing_lock="restart_when_needed")
def restart_when_needed(timestamp: int) -> str:
    """D-JOB-TIMES: the restart the server or the portal needs, in the restart window
    (off until a sysadmin turns it on)."""
    return restart_window.run_if_needed()


@app.periodic(cron="*/10 * * * *")
@app.task(queue="maintenance", queueing_lock="health_alerts")
def health_alerts(timestamp: int) -> int:
    """Alerts from inside the worker. (If the worker itself stops, the VM's
    hoa-health timer, which runs health_check --alert in the web container,
    notices the stale heartbeat.)"""
    from core.health import alert, run_checks

    return alert(run_checks())


@app.periodic(cron="41 * * * *")  # hourly
@app.task(queue="maintenance", queueing_lock="provider_checks")
def provider_checks(timestamp: int, force: bool = False) -> int:
    """Automated provider tests (D107): every configured outside service is
    checked once an hour (Gemini by its own task, gemini_check); results older than 90 days are
    removed. The 10-minute health alerts email any change of state.
    ``force`` ("Test providers now"): every configured provider."""
    from core import provider_checks as checks

    checks.purge()
    return len(checks.run_all(force=force))


@app.periodic(cron="3 * * * *")  # hourly
@app.task(queue="maintenance", queueing_lock="server_sample")
def server_sample(timestamp: int) -> bool:
    """D-SYSADMIN: this hour's memory reading for the System administration
    graph (sizes only), from the VM agent's last report."""
    from core import ops_trends

    return ops_trends.record_sample()


@app.periodic(cron="* * * * *")
@app.task(queue="maintenance", queueing_lock="gemini_check")
def gemini_check(timestamp: int) -> int:
    """The Gemini provider test (owner 2026-12-17; D-AI-CHECKS 2026-12-18): runs each
    minute and tests only when the board's Help assistant settings say a test is due
    (every 15 minutes around the clock by default, every 2 while Gemini is down),
    skipped when a real AI request just worked (core.provider_checks._gemini_due)."""
    from core import provider_checks as checks

    return len(checks.run_all(only="gemini"))


@schedule.local("11 5 * * 1")  # Mondays (community time)
@app.task(queue="maintenance", queueing_lock="read_service_bills", lock="read_service_bills")
def read_service_bills(timestamp: int) -> int:
    """D-SERVICE-COSTS: what Twilio, Amazon and Cloudflare charge, once a week (Amazon
    charges a cent for each request) or on Read the bills now. One read at a time (``lock``),
    so a second press never asks Amazon twice."""
    from core import service_bills
    from operations import service_invoices

    read = sum(1 for result in service_bills.read_all().values() if result == "ok")
    service_invoices.enter_all()  # D-SERVICE-INVOICES: each month that can't change any more
    return read


@schedule.local("41 4 * * *")  # daily (community time); the 1st's before the provider's invoices
@app.task(queue="maintenance", queueing_lock="control_checkin", lock="control_checkin")
def control_checkin(timestamp: int) -> str:
    """D-CONTROL-CHECKIN: version, homes and counts of use to the provider's control portal,
    once its address and key are saved. Nothing comes back."""
    from core import control_checkin as checkin

    return checkin.check_in()


@app.periodic(cron="47 * * * *")  # hourly
@app.task(queue="maintenance", queueing_lock="expire_update_logs")
def expire_update_logs(timestamp: int) -> int:
    """Show the last update log (0.80.0): its text is cleared after
    host_tasks.UPDATE_LOG_KEEP; the task row stays as the history."""
    from core.host_tasks import expire_update_logs as expire

    return expire()


@schedule.local("23 3 * * *")  # daily (community time)
@app.task(queue="maintenance", queueing_lock="purge_server_errors")
def purge_server_errors(timestamp: int) -> int:
    """Server error counts and signatures are kept RETENTION_DAYS (D45)."""
    from core.errors import purge

    return purge()


@schedule.local("26 3 * * *")  # daily (community time)
@app.task(queue="maintenance", queueing_lock="purge_expired_cache")
def purge_expired_cache(timestamp: int) -> int:
    """Expired rows of the shared cache (sign-in lockouts, rate limits) are deleted
    nightly: with room for a million entries a cull rarely runs, so they would otherwise
    stay (release 0.145 stand-in SIR-512, catch-up #325). Live entries are never touched."""
    from core.cache_purge import purge

    return purge()


@schedule.local("19 9 * * *")  # daily (community time)
@app.task(queue="maintenance", queueing_lock="emergency_sheet_reminder")
def emergency_sheet_reminder(timestamp: int) -> int:
    """D-EMERGENCY-SHEET: the printed sheet is out of date, not confirmed in
    its envelope, or due for a check: email the sysadmins and the board."""
    from core.emergency_sheet import remind

    return remind()


@schedule.local("29 3 * * *")  # daily (community time)
@app.task(queue="maintenance", queueing_lock="purge_issue_records")
def purge_issue_records(timestamp: int) -> int:
    """Error reports (0.82.0): logged problems and short tracebacks are
    kept core.issue_log.RETENTION_DAYS (7)."""
    from core.issue_log import purge

    return purge()


@schedule.local("37 3 * * *")  # daily (community time)
@app.task(queue="maintenance", queueing_lock="remove_old_jobs", pass_context=True)
async def remove_old_jobs(context, timestamp: int) -> None:
    """Finished background jobs are kept two weeks, then removed, so the job
    tables do not grow forever (optimization review A7)."""
    from procrastinate import builtin_tasks

    await builtin_tasks.remove_old_jobs(
        context,
        max_hours=24 * 14,
        remove_failed=True,
        remove_cancelled=True,
        remove_aborted=True,
    )


@schedule.local("53 2 * * *")  # daily (community time)
@app.task(queue="maintenance", queueing_lock="growth_snapshot")
def growth_snapshot(timestamp: int) -> bool:
    """Database and disk sizes for the 90-day trend (D74); old hourly
    tallies and old job runs (D-JOB-LOG) are removed at the same time."""
    from core import growth, job_log, ops_timeline

    ops_timeline.purge_tallies()
    job_log.purge()
    return growth.snapshot() is not None


@app.task(queue="maintenance", queueing_lock="reencrypt_vendor_documents")
def reencrypt_vendor_documents() -> int:
    """After the vendor document key is rotated on Keys and connections (D93):
    rewrite every stored vendor document under the new key. Reads the keys
    afresh (not this process's 15-second copy)."""
    from core import credentials
    from operations import vendor_onboarding

    credentials.forget()
    return vendor_onboarding.reencrypt_all()


@app.periodic(cron="7,22,37,52 * * * *")  # every 15 minutes
@app.task(queue="maintenance", queueing_lock="apply_delayed_actions")
def apply_delayed_actions(timestamp: int) -> int:
    """Delayed-with-notice actions (D111) whose notice period has passed."""
    from core import delayed

    return delayed.apply_due()


@app.periodic(cron="*/5 * * * *")
@app.task(queue="maintenance", queueing_lock="backup_schedule")
def backup_schedule(timestamp: int) -> str:
    """Ask for the scheduled backup at its time, and for pruning after each
    backup (D118); the server's agent does the work."""
    from core import backup_schedule as schedule

    return schedule.run_scheduled()


@app.periodic(cron="*/10 * * * *")
@app.task(queue="maintenance", queueing_lock="host_task_results")
def host_task_results(timestamp: int) -> int:
    """Email a finished server task's result again when no message went the first
    time (the mail service was away); the agent itself runs only with a task."""
    from core import host_tasks

    return host_tasks.notify_finished()


@app.periodic(cron="11 * * * *")  # hourly; acts once a quarter (community time)
@app.task(queue="maintenance", queueing_lock="dr_test_schedule")
def dr_test_schedule(timestamp: int) -> bool:
    """The quarterly disaster recovery test (D137): asks the server agent
    for it once this quarter's slot has come (core.dr_test.schedule_due)."""
    from core import dr_test

    return dr_test.schedule_due() is not None


@app.task(queue="maintenance", queueing_lock="run_paused_job")
def run_paused_job(name: str):
    """The test box (D132): one paused people-facing job, run once because a
    sysadmin asked for it on Server tasks (core.environment.run_by_hand)."""
    from core import environment

    if name not in environment.JOBS_BY_NAME:
        return None
    return environment.run_job_now(name)


@app.periodic(cron="11,26,41,56 * * * *")  # every 15 minutes
@app.task(queue="maintenance", queueing_lock="test_copy_keys")
def test_copy_keys(timestamp: int) -> dict:
    """The masked copy (D132): publish this box's public key for the Test box
    page (never the private one), and on the test box write the signed
    heartbeat production's soak rule reads."""
    from core import testcopy

    return testcopy.publish_keys_and_heartbeat()


@app.periodic(cron="17 * * * *")  # hourly
@app.task(queue="maintenance", queueing_lock="record_chain_seal")
def record_chain_seal(timestamp: int) -> int:
    """Seal new append-only records into their tables' hash chains (D-CHAIN)."""
    from core import record_chain

    return record_chain.seal_all()["rows"]


@schedule.local("47 3 * * *")  # nightly (community time)
@app.task(queue="maintenance", queueing_lock="record_chain_nightly")
def record_chain_nightly(timestamp: int) -> bool:
    """Seal, verify every chain against its seals and the off-site anchors,
    and anchor the heads off-site only when all match (D-CHAIN). A mismatch
    is audited, put on the incident timeline and emailed; never repaired."""
    from core import record_chain

    return record_chain.nightly().ok


# --- Keys only the worker opens (D-KEYS) ------------------------------------------------


@app.periodic(cron="*/10 * * * *")
@app.task(queue="maintenance", queueing_lock="rewrap_credentials")
def rewrap_credentials(timestamp: int) -> int:
    """Give each web-readable saved key its copy under the web key in use
    (after a restore, the test box's kept keys or a new web key); the server's
    one-shot keys-rewrap does the same before web starts."""
    from core import kek_rotation

    try:
        return kek_rotation.rewrap().wrapped
    except kek_rotation.RotationError:
        return 0


@app.task(queue="maintenance", retry=0)
def test_saved_credentials(service_key: str, values: dict, actor_id: int) -> bool:
    """Keys and connections' test of a saved key that only the worker opens
    (D-KEYS): ``values`` are the settings typed for the test, never a secret.
    The result is kept for the person who asked and audited."""
    from core import credential_checks, credentials

    if service_key not in credentials.BY_KEY:
        return False
    return credential_checks.run_for_worker(service_key, values, actor_id).ok


@app.task(queue="maintenance", retry=0)
def offsite_lock_on(actor_id: int) -> bool:
    """Off-site backups -> Turn on object lock (D136), asked for on Keys and
    connections: the bucket's write key is the worker's alone (D-KEYS), so the
    worker turns it on. Audited (state only); the person sees the result on
    Keys and connections and in the audit log."""
    from django.contrib.auth import get_user_model
    from django.core.cache import cache

    from audit.services import record_event
    from core import offsite

    actor = get_user_model().objects.filter(pk=actor_id).first()
    try:
        state = offsite.turn_on_lock()
    except offsite.OffsiteError as exc:
        record_event(
            "system.offsite_lock_set", actor=actor, outcome="failure", metadata={"ok": False}
        )
        cache.set(offsite.LOCK_RESULT_KEY, {"ok": False, "words": str(exc)[:300]}, 3600)
        return False
    record_event("system.offsite_lock_set", actor=actor, metadata={"ok": True})
    cache.set(offsite.LOCK_RESULT_KEY, {"ok": True, "words": f"Object lock: {state}."}, 3600)
    return True


@app.task(queue="maintenance", retry=0)
def seal_pro_token(task_id: int) -> bool:
    """Turn on Livepatch or Re-apply host security (D136): the saved Ubuntu
    Pro token is the worker's alone (D-KEYS, 2026-12-02), so the worker seals
    it for the server's agent into the waiting task and requests it. The
    argument is the task's id only."""
    from core import host_tasks

    return host_tasks.seal_pro_token(task_id)


@app.task(queue="default", retry=0)
def background_run(run_id: int) -> str:
    """One button press whose work runs here while the page shows its
    progress (core/background.py). No retry: a failure is shown in plain
    words and the person presses again; a worker restart is picked up by
    background_resume."""
    from core import background

    return background.execute(run_id)


@app.periodic(cron="*/5 * * * *")
@app.task(queue="maintenance", queueing_lock="background_resume")
def background_resume(timestamp: int) -> int:
    """Runs a worker restart left waiting or half done are queued again
    (or ended with a plain message), so no page shows "working" forever."""
    from core import background

    return background.resume_stalled()


@app.periodic(cron="*/5 * * * *")
@app.task(queue="maintenance", queueing_lock="failed_work_sweep")
def failed_work_sweep(timestamp: int) -> bool:
    """D-FAILED-WORK: what failed, was cut off or never started is run again where that is
    safe; the board is told of the rest."""
    from core import failed_work

    return failed_work.sweep()


@app.periodic(cron="*/10 * * * *")
@app.task(queue="maintenance", queueing_lock="prune_presence")
def prune_presence(timestamp: int) -> int:
    """D-BUSY: forget browsers not used for half an hour (core.busy)."""
    from core import busy

    return busy.prune()
