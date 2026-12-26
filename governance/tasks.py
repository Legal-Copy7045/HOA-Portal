from procrastinate import RetryStrategy
from procrastinate.contrib.django import app

from core import schedule


@app.task(queue="default")
def flush_secret_choices(kind: str, target_id: int) -> int:
    """After a secret ballot, election ballot or anonymous survey response
    commits: write pooled choices once enough wait (D56). Separate
    transaction from every cast, by construction."""
    from governance import mixing

    return mixing.flush(kind, int(target_id))


@app.task(queue="email", queueing_lock="presidents_letter_email", retry=3)
def email_presidents_letter(published_id: int) -> dict:
    """After the Annual Board Letter is published (D128): email it once to
    owners who take notices by email (the paper mailing covers the rest)."""
    from governance import presidents_letter

    return presidents_letter.send_emails(int(published_id))


@schedule.local("17 7 * * *")  # each morning (community time), 0.60.0
@app.task(queue="email", queueing_lock="resolution_summary", retry=3)
def resolution_summary(timestamp: int) -> dict | int:
    """One email per homeowner login listing the resolutions and policies
    passed since their last summary (nothing on a day with none); a weekly
    digest reader gets them in the digest instead."""
    from core import environment
    from governance import resolution_summary as summary

    if environment.paused("resolution_summary"):  # the test box (D132)
        return 0
    return summary.send_summaries()


@schedule.local("43 3 * * *")  # nightly (community time)
@app.task(queue="maintenance", queueing_lock="withhold_vote_records")
def withhold_vote_records(timestamp: int) -> int:
    """A private decision's PDF record leaves the library of a member whose own matter it
    became since it was made (#576), and a coming meeting's packet no longer names a paper
    withheld from one of its readers since it was built (#615)."""
    from governance import minutes_withheld, packets, vote_record

    vote_record.withhold_private()
    minutes_withheld.withhold_filed()
    packets.rebuild_coming()
    return 0


@app.task(queue="maintenance", retry=RetryStrategy(max_attempts=6, exponential_wait=6))
def rebuild_private_packet(meeting_id: int, since: str) -> bool:
    """A packet that could not be built again when one of its items was made private (#615)."""
    from django.utils.dateparse import parse_datetime

    from governance import packets

    return packets.rebuild_for_new_recusals(
        int(meeting_id), made_private=True, since=parse_datetime(since)
    )


@app.periodic(cron="19 * * * *")  # hourly
@app.task(queue="maintenance", queueing_lock="secret_choice_sweep")
def sweep_secret_choices(timestamp: int) -> int:
    """Safety net: flush anything the after-commit task missed, and
    everything for votes, elections and surveys that can take no more."""
    from governance import mixing

    return mixing.sweep()


@app.periodic(cron="*/5 * * * *")  # every five minutes
@app.task(queue="maintenance", queueing_lock="close_due_votes")
def close_due_votes(timestamp: int) -> int:
    """Close every vote, election and survey whose deadline has passed,
    through the normal close services as SYSTEM (D61): pooled secret
    choices are written and the results become final."""
    from governance import window

    return window.close_due()


@app.periodic(cron="*/15 * * * *")  # every fifteen minutes
@app.task(queue="maintenance", queueing_lock="vote_deadline_reminders")
def vote_deadline_reminders(timestamp: int) -> int:
    """About 48 hours before a formal vote or an election closes, remind the
    owners of homes that have not voted, once (D61)."""
    from core import environment
    from governance import window

    if environment.paused("vote_deadline_reminders"):  # the test box (D132)
        return 0

    return window.send_reminders()


@schedule.local("5 5 * * *")  # each morning (community time)
@app.task(queue="maintenance", queueing_lock="prepare_meetings")
def prepare_meetings(timestamp: int) -> int:
    """Fill the next board meeting's agenda, draft its notice and build its packet, once
    the board turned it on (D-MEETING-PREP). Sends nothing to owners. Then ask a director
    whose seat starts today for their answer to an open written consent."""
    from core.job_parts import Parts
    from governance import agenda, meeting_prep

    parts = Parts("prepare_meetings")  # a failed preparation never leaves a director unasked
    done = parts.run("prepare", lambda: sum(meeting_prep.run().values()))
    asked = parts.run("ask", agenda.ask_new_directors)
    parts.finish()
    return done + asked


@app.periodic(cron="*/15 * * * *")  # every fifteen minutes
@app.task(queue="maintenance", queueing_lock="board_agenda")
def board_agenda(timestamp: int) -> int:
    """D124: close written consents past their deadline (a lapsed one moves
    to the next board meeting) and feed the agenda from its approval sources
    and the governance calendar."""
    from core.job_parts import Parts
    from governance import agenda, packet_notice

    # Each part on its own, so one that raises never holds up the others.
    parts = Parts("board_agenda")
    closed = parts.run("close", agenda.close_due)
    reminded = parts.run("remind", agenda.send_reminders)
    told = parts.run("packet", packet_notice.send_due)  # D197: the board packet is ready
    synced = parts.run("sync", agenda.sync_sources)
    parts.finish()
    return closed + reminded + told + synced
