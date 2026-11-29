"""Stage tracker paths (D99) for votes and elections (their own state
machines, governance/window.py). States only: never who chose what."""

from core.workflow import stage, track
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

# The President's letter (D128): states only, never the text or the facts.
from governance.models_letter import LetterState  # noqa: E402

PRESIDENTS_LETTER = track(
    "governance.presidentsletter",
    [
        stage(
            "Checking the facts", LetterState.FACTS, who="The board: check and approve the facts"
        ),
        stage("Writing the letter", LetterState.DRAFTING, who="The board: draft and send it"),
        stage("With the board", LetterState.BOARD_REVIEW, who="Another board member: approve it"),
        stage("Approved", LetterState.APPROVED, who="The signer: sign and publish it"),
        stage("Published", LetterState.PUBLISHED),
    ],
)
