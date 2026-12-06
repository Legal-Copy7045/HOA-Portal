from procrastinate.contrib.django import app

from core import schedule


@schedule.local("41 3 * * *")  # daily, 03:41 community time
@app.task(queue="maintenance", queueing_lock="prune_site_use")
def prune_site_use(timestamp: int) -> int:
    """Delete site use counts older than 13 months and search words older than
    90 days (analytics.services)."""
    from analytics.services import prune

    return prune()
