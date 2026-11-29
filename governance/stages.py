"""Stage tracker paths (D99) for votes and elections (their own state
machines, governance/window.py). States only: never who chose what."""

from core.workflow import outcome, stage, track
from governance.models import ElectionState, VoteStatus

VOTE = track(
    "governance.vote",
    [
        stage("Draft", VoteStatus.DRAFT, who="The board: open the vote"),
        stage("Voting open", VoteStatus.OPEN, who="Owners: vote"),
        stage("Closed", VoteStatus.CLOSED),
    ],
    state=lambda vote: vote.status,
    due=lambda vote: vote.closes_at if vote.status == VoteStatus.OPEN else None,
)

ELECTION = track(
    "governance.election",
    [
        stage(
            "Taking nominations",
            ElectionState.NOMINATIONS,
            who="The board: open voting once nominations are in",
        ),
        stage("Voting open", ElectionState.VOTING, who="Owners: vote"),
        stage("Voting closed", ElectionState.CLOSED, who="The board: certify the results"),
        stage("Results certified", ElectionState.CERTIFIED),
    ],
    due=lambda e: e.voting_closes_at if e.state == ElectionState.VOTING else None,
)


def _agenda_who(item, viewer) -> str:
    from governance.models_agenda import AgendaState

    if item.state == AgendaState.PROPOSED:
        return "The board: send it for approval"
    if item.state in (AgendaState.SENT, AgendaState.VOTING):
        return "The board: vote" if item.meeting_id is None else "The board: at the meeting"
    if item.state == AgendaState.ADOPTED:
        return "The board: apply it to its source"
    return ""


def _agenda_due(item):
    from governance.models_agenda import AgendaState, BoardDecision

    if item.state not in (AgendaState.SENT, AgendaState.VOTING):
        return item.due_on
    if item.meeting_id:
        return item.meeting.starts_at
    d = BoardDecision.objects.filter(item=item, result__isnull=True).order_by("-pk").first()
    return d.closes_at if d else None


# D123: a board agenda item, from proposed to recorded (board pages only).
AGENDA_ITEM = track(
    "governance.agendaitem",
    [
        stage("Proposed", "proposed", who=_agenda_who),
        stage("Sent", "sent", who=_agenda_who),
        stage("Voting", "voting", who=_agenda_who),
        stage("Adopted", "adopted", who=_agenda_who),
        stage("Recorded", "recorded"),
    ],
    [
        outcome("Not adopted", "failed", who="The board: send it again or withdraw it"),
        outcome("Lapsed", "lapsed", who="The board: put it on the next meeting"),
        outcome("Discussed", "noted"),
        outcome("Withdrawn", "withdrawn"),
    ],
    due=_agenda_due,
)
