"""Stage tracker paths (D99) for sign-in resets (two board members, D5) and
self-service account recovery (D58). States and times only: never a code."""

from core.workflow import outcome, stage, track, you_or


def _reset_visited(reset) -> list[str]:
    out = ["awaiting_approval"]
    if reset.approved_at:
        out.append("awaiting_code")
    return [*out, reset.status]


SIGNIN_RESET = track(
    "accounts.mfareset",
    [
        stage("Requested", "awaiting_approval", who="Another board member: approve it"),
        stage(
            "Approved: code handed over",
            "awaiting_code",
            who="The person: set up a new sign-in with the code",
        ),
        stage("Completed", "completed"),
    ],
    [
        outcome("Canceled", "cancelled"),
        outcome("Lapsed without approval", "expired"),
        outcome("Code expired", "code_expired"),
        outcome("Code locked", "code_locked"),
    ],
    state=lambda reset: reset.status,
    visited=_reset_visited,
    due=lambda reset: (
        reset.request_expires_at
        if reset.status == "awaiting_approval"
        else reset.code_expires_at
        if reset.status == "awaiting_code"
        else None
    ),
)


def _recovery_state(row) -> str:
    """The recovery's status, with the board's shorter wait (D104) as its
    own branch while it waits: proposed, then shortened."""
    status = row.status
    if status != "waiting":
        return status
    if row.shortened:
        return "shortened"
    from accounts import recovery_shorten

    return "shorten_proposed" if recovery_shorten.pending(row) is not None else status


def _recovery_visited(row) -> list[str]:
    out = ["waiting"]
    if row.shortened:
        out.append("shortened")
    if row.completed_at or row.status in ("ready", "expired"):
        out.append("ready")
    return [*out, _recovery_state(row)]


def _shorten_who(row, viewer) -> str:
    if row.shortened:
        return "Nobody: it can still be canceled from any alert until the shorter wait ends"
    from accounts import recovery_shorten

    # The proposer too, where the approval rule lets one person finish it.
    waiting = recovery_shorten.pending(row)
    if (
        waiting is not None
        and viewer is not None
        and waiting.proposed_by_id == viewer.pk
        and not recovery_shorten.decide_refusal(viewer, waiting)
    ):
        return "You: approve the shorter wait, or withdraw it"
    return "Another board member: approve or decline the shorter wait"


ACCOUNT_RECOVERY = track(
    "accounts.accountrecovery",
    [
        stage(
            "Waiting period",
            "waiting",
            who="Nobody: it can be canceled from any alert until the wait ends",
        ),
        stage(
            "Wait shortened by the board",
            "shorten_proposed",
            "shortened",
            branch=True,
            who=_shorten_who,
        ),
        stage(
            "Ready",
            "ready",
            who=you_or(
                "account_recovery.cancel",
                "The account holder: set up a new sign-in",
                "You: set up a new passkey or app",
            ),
        ),
        stage("Completed", "completed"),
    ],
    [outcome("Canceled", "cancelled"), outcome("Expired", "expired")],
    state=_recovery_state,
    visited=_recovery_visited,
    due=lambda row: (
        row.effective_ready_at
        if row.status == "waiting"
        else row.expires_at
        if row.status == "ready"
        else None
    ),
    labels={
        "shorten_proposed": "Waiting for a second board member",
        "shortened": "Shorter wait approved",
    },
)
