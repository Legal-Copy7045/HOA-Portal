from procrastinate.contrib.django import app

from audit.services import purge_expired_ip_addresses
from core import schedule


@schedule.local("17 3 * * *")  # daily, 03:17 community time
@app.task(queue="maintenance", queueing_lock="purge_expired_ip_addresses")
def purge_expired_ips(timestamp: int) -> int:
    return purge_expired_ip_addresses()


@app.periodic(cron="*/10 * * * *")
@app.task(queue="maintenance", queueing_lock="record_background_runs")
def record_background_runs(timestamp: int) -> int:
    """The activity log's background tasks (0.109.0, D-ACTIVITY): copy each
    newly finished job before the worker's two-week clean-up removes it."""
    from audit import background

    return background.collect()


@schedule.local("21 0 * * *")  # daily, just after midnight community time
@app.task(queue="maintenance", queueing_lock="summarise_background_day")
def summarise_background_day(timestamp: int) -> int:
    """Yesterday's scheduled tasks: runs and failures per task (D-ACTIVITY)."""
    from audit import background

    return background.summarise()
