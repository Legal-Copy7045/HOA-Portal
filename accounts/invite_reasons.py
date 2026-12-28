"""Why an invitation link or letter code no longer works (D-INVITE-WHY).

Someone who already activated their account and taps the old email again only
needs to sign in; someone holding an expired link needs a new one. Until now
both read the same refusal. Only the full link or code gets the specific
answer (it is looked up by its hash, as the invitation itself is): anything
else stays the general one, and no name, email or home is ever shown.
"""

from __future__ import annotations

from django.db.models import Q
from django.utils import timezone

from accounts import services
from accounts.models import Invitation, InvitationChannel
from core.scoping import system_access

USED, HOME_USED, REPLACED, EXPIRED = "used", "home_used", "replaced", "expired"
MERGED = "merged"


def why(code_hash: str) -> dict:
    """{"why": USED | HOME_USED | REPLACED | EXPIRED, "letter": bool,
    "setup": the login exists but has no way to sign in yet, "expired_on": date}
    for the hash of a link or code that was real, else {}."""
    if not code_hash:
        return {}
    with system_access("invitation: why it no longer works"):
        rows = list(
            Invitation.objects.filter(
                Q(token_hash=code_hash) | Q(past_hashes__contains=[code_hash])
            ).select_related("person")
        )
        if not rows:
            return {}
        letter = rows[0].channel == InvitationChannel.PAPER
        # Full review 1228 A1: the board merged two records of this person and the
        # invitation was closed with the duplicate. Said plainly; nothing else is told.
        if len(rows) == 1 and rows[0].person.merged_into_id and rows[0].accepted_at is None:
            return {"why": MERGED, "letter": letter}
        # The board corrected the email since: that mailbox is told nothing.
        on_file = (rows[0].person.email or "").strip().lower()
        if rows[0].channel == InvitationChannel.EMAIL and not services.matches_record(rows[0]):
            return {}
        if rows[0].channel == InvitationChannel.COOWNER and on_file not in ("", rows[0].email):
            return {}
        # A login that never had a way to sign in is sent new setup links (#658): for it an
        # older link was replaced or ran out, and "just sign in" would lead nowhere.
        logins = [r.person for r in rows if r.person.user_id is not None]
        set_up = [p for p in logins if services.setup_again_refusal(p)]
        out = {"letter": letter, "setup": bool(logins) and not set_up}
        # One code covers the owners of a home: which of them is typing isn't known.
        used = {**out, "why": USED if len(rows) == 1 else HOME_USED}
        accepted = any(r.accepted_at is not None for r in rows)
        if set_up and (accepted or len(rows) == 1):
            return used
        newer = (
            Invitation.objects.pending()
            .filter(person__in=[r.person_id for r in rows], channel=rows[0].channel)
            .exclude(token_hash__in=["", code_hash])
            .exists()
        )
        if newer:
            return {**out, "why": REPLACED}
        if accepted:
            return used
        ended = [r for r in rows if r.revoked_at is None and r.expires_at <= timezone.now()]
        if ended:
            on = timezone.localdate(max(r.expires_at for r in ended))
            # A shared letter: whose login is unfinished isn't told, the board helps.
            setup = out["setup"] and len(rows) == 1
            return {**out, "setup": setup, "why": EXPIRED, "expired_on": on}
    return {}


def why_token(token: str) -> dict:
    if not token or len(token) > 100:
        return {}
    return why(services.token_hash(token))
