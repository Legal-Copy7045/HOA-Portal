"""Initial setup mode (owner's request, D112).

On from a fresh install (``bootstrap_first_officer``) and on the Blank demo
dataset, until every step of the Community setup wizard is complete; then it
switches off by itself, for good, audited and announced to the board. A board
member may end it early (one person, at once).

While it is on:

* a step that needs a second person (a second approval, a different board
  member, the always-two floors of D111) can be completed by **one board
  member with a fresh second factor** (``core/fresh_mfa.py``). The record is
  a ``core.SoloApproval`` (append-only) and the audit event
  ``setup_mode.approved_alone``: pages say "approved alone in setup mode";
* a delayed-with-notice action (``core/delayed.py``) takes effect at once;
* so that no real money moves while one person holds every power, Allow live
  payments can't be switched on, so a live Stripe payments key can be saved
  but takes no payment (D-LIVE-KEY-EARLY); Keys and connections refuses a
  live key for a Stripe financial account and a SimpleFIN Setup Token or
  Access URL for any bridge but SimpleFIN's demo bridge (checked before the
  token is claimed, D123), and one-time payments, automatic payment charges
  and disbursement checks that would move real money (a live Stripe key, or
  the production deployment) are refused (:func:`refuse_real_money`).

What it never changes: own-matter refusals (``core/conflicts.py``: nobody
advances their own home's matter), self-grants, the manager never decides,
the owner account recovery wait (D58), restore from a backup (D98) and the
owners' vote on a special assessment (Declaration section 8.6).

Entering it again after it ended: only where demo data is allowed (the POC or
local development, never production settings), by a sysadmin with a fresh
second factor, audited and told to the board (:func:`reenter`).

Reopening it on any portal, the live one included (D-SETUPREOPEN, owner
2026-12-13: "Setup mode reopened by 2 board members (one of which can
request, another approves)"): one board member requests it with a reason
(:func:`request_reopen`), a DIFFERENT board member agrees on the Initial
setup mode page or Decisions waiting (``core.delayed.agree``), both with a
fresh passkey or app check (approval rule ``setup_mode.reopen``: no
fallbacks, so neither setup mode nor a sole board member nor a wait lets one
person do it). Both are audited by name and the board is emailed at each
step; a request nobody agrees to lapses after 7 days. Reopening starts a new
Setup guide run, so it ends again when that run is complete or a board
member ends it. A restore from a recovery kit (a new server's step) stays
refused: the record kind is ``reopened``, never ``started`` or ``reentered``.
"""

from __future__ import annotations

import contextlib
import datetime
import logging

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core import policy

logger = logging.getLogger(__name__)

BANNER = "Initial setup mode: one person can approve everything; ends when setup is complete"
ALONE_WORDS = "approved alone in setup mode"
LIVE_STRIPE_PREFIXES = ("sk_live_", "rk_live_")
REENTRY_STAGES = ("poc", "local")
# D-SETUPREOPEN: the approval rule and the notice kind of a reopening.
REOPEN_RULE = "setup_mode.reopen"
REOPEN_KIND = "setup_mode.reopen"
REOPEN_EXPIRES_HOURS = 7 * 24
# Owner 2026-12-13 (decision card): a reopening ends by itself after 72 hours,
# and only the two board members who reopened it may complete steps alone.
REOPEN_HOURS = 72


class SetupModeError(Exception):
    """A refusal; the message is safe to show."""


def _events():
    from core.models import SetupModeEvent

    return SetupModeEvent.objects


def latest():
    return _events().order_by("-at", "-id").first()


def on() -> bool:
    from core import request_cache
    from core.models import SetupModeEvent

    # Read once per page (core.request_cache; a form sent always reads it).
    row = request_cache.remember("setup_mode.latest", latest)
    if row is not None and row.kind == SetupModeEvent.Kind.REOPENED:
        # D-SETUPREOPEN: a reopening lasts REOPEN_HOURS at most (the worker
        # records the end: :func:`end_lapsed_reopen`).
        return timezone.now() < row.at + datetime.timedelta(hours=REOPEN_HOURS)
    return row is not None and row.kind in (
        SetupModeEvent.Kind.STARTED,
        SetupModeEvent.Kind.REENTERED,
    )


def first_setup() -> bool:
    """The first setup after a fresh install, not setup mode entered or opened again."""
    from core import request_cache
    from core.models import SetupModeEvent

    event = request_cache.remember("setup_mode.latest", latest)
    return event is not None and event.kind == SetupModeEvent.Kind.STARTED


def _audit(event, actor=None, request=None, outcome="success", **metadata):
    from audit.services import record_event

    record_event(
        event,
        actor=None if actor is policy.SYSTEM else actor,
        request=request,
        outcome=outcome,
        metadata=metadata,
    )


def _tell_board(subject: str, body: str) -> None:
    from django.urls import reverse

    from comms.notify import mail_board
    from community.services import board_emails

    link = settings.PORTAL_BASE_URL + reverse("setup_mode")

    def go():
        try:
            mail_board(
                board_emails(), subject=subject, body=f"{body}\n\n{link}", urgent=True, area="Setup"
            )
        except Exception as exc:  # the change stands; only the notice failed
            logger.warning("setup_mode.board_not_told", extra={"exc_type": type(exc).__name__})

    transaction.on_commit(go)


def tell_board(subject: str, body: str) -> None:
    """Email the board about something done in setup mode (after commit)."""
    _tell_board(subject, body)


def start(*, reason: str = "fresh install"):
    """Turn setup mode on for a fresh install (no setup-mode record yet).
    Returns the record, or None when the database has had setup mode before
    (it never comes back by itself)."""
    from core.models import SetupModeEvent

    if _events().exists():
        return None
    with transaction.atomic():
        row = SetupModeEvent.objects.create(kind=SetupModeEvent.Kind.STARTED, reason=reason[:300])
        _audit("setup_mode.started", reason=reason[:60])
    return row


def mark_complete_for_demo():
    """The full demo dataset (oak_creek) has setup complete: two-person rules
    apply from the start, as the tests and the walkthrough expect."""
    from core.models import SetupModeEvent

    if on() or not _events().exists():
        with transaction.atomic():
            row = SetupModeEvent.objects.create(
                kind=SetupModeEvent.Kind.COMPLETED, reason="demo dataset: setup complete"
            )
            _audit("setup_mode.ended", how="demo_dataset")
        return row
    return None


# --- Completing alone -------------------------------------------------------------------


def _board(actor) -> bool:
    return actor is not policy.SYSTEM and policy.roles_for(actor).has(policy.BOARD)


def may_act_alone(actor, request) -> bool:
    """Setup mode is on, ``actor`` is a current board member and ``request``
    carries a fresh second factor (never while demo-switched), within the
    security level's one window (D168). The fresh check stands in for the
    second person here, so it stays even for steps that otherwise ask for
    none."""
    if actor is None or actor is policy.SYSTEM or request is None:
        return False
    from core import sole_board

    if sole_board.may_act_alone(actor, request):
        # The sole board member (D177): the same completion, recorded as
        # approved alone by the sole board member (``record_alone``).
        return True
    if not may_use_alone(actor):
        return False
    from core import fresh_mfa

    return fresh_mfa.is_fresh(request)


def reopen_pair() -> tuple[int | None, int | None]:
    """(requester id, approver id) of the reopening in force, or (None, None)."""
    from core import request_cache

    return request_cache.remember("setup_mode.reopen_pair", _read_reopen_pair)


def _read_reopen_pair():
    from core.models import DelayedAction, DelayedActionEvent

    if not reopened():
        return None, None
    # One reopening at a time: the newest one that took effect is in force.
    action = (
        DelayedAction.objects.filter(kind=REOPEN_KIND, events__kind=DelayedActionEvent.Kind.APPLIED)
        .order_by("-proposed_at", "-id")
        .first()
    )
    if action is None:
        return None, None
    approver = _approver(action)
    return action.proposed_by_id, getattr(approver, "pk", None)


def may_use_alone(actor) -> bool:
    """``actor`` may complete steps alone in setup mode (a fresh check still
    needed): setup mode is on and they are a board member; when it was
    reopened, only the two board members who reopened it (owner 2026-12-13)."""
    if actor is None or actor is policy.SYSTEM or not on() or not _board(actor):
        return False
    if reopened():
        return getattr(actor, "pk", None) in reopen_pair()
    return True


def fresh_needed_words() -> str:
    from core import fresh_mfa

    return (
        "In initial setup mode you can complete this alone: confirm it's you with your passkey "
        f"or authenticator app first (the check lasts {fresh_mfa.window_words()}), then try "
        "again."
    )


def refusal(words: str) -> str:
    """``words`` (why a second person is needed), plus how setup mode or the
    sole board member rule (D177) helps when it applies."""
    from core import fresh_resume, sole_board

    user = getattr(sole_board.current_request(), "user", None)
    if sole_board.asked_without_check(user):
        return f"{words} {fresh_resume.offer(sole_board.fresh_needed_words())}"
    # Never told to someone it can't help (the manager; a board member who did
    # not reopen setup mode).
    if on() and (user is None or may_use_alone(user)):
        return f"{words} {fresh_resume.offer(fresh_needed_words())}"
    return words


def _target(obj) -> tuple[str, str]:
    return obj._meta.label_lower[:60], str(obj.pk)[:32]


def record_alone(actor, request, action: str, obj):
    """Record that ``actor`` completed ``action`` on ``obj`` alone in setup
    mode (append-only, audited). Outside setup mode, the sole board member
    (D177): recorded with that basis (``core.sole_board.record``)."""
    from core import sole_board
    from core.models import SoloApproval

    if not (on() and _board(actor)) and sole_board.applies(actor):
        return sole_board.record(actor, request, action, obj)
    target_type, target_id = _target(obj)
    row = SoloApproval.objects.create(
        action=action[:60], target_type=target_type, target_id=target_id, by=actor
    )
    _audit(
        "setup_mode.approved_alone",
        actor,
        request,
        action=action[:60],
        target_type=target_type,
        target_id=target_id,
    )
    return row


def approved_alone(obj, action: str | None = None) -> bool:
    from core.models import SoloApproval

    if obj is None or getattr(obj, "pk", None) is None:
        return False
    target_type, target_id = _target(obj)
    qs = SoloApproval.objects.filter(target_type=target_type, target_id=target_id)
    if action:
        qs = qs.filter(action=action)
    return qs.exists()


def alone_words(obj=None) -> str:
    """How a page names a step completed alone: by the record's basis (D177:
    "approved alone (sole board member)"), else by what applies now."""
    from core import sole_board
    from core.models import ApprovalRuleUse, SoloApproval

    if obj is not None and getattr(obj, "pk", None) is not None and hasattr(obj, "_meta"):
        target_type, target_id = _target(obj)
        basis = (
            SoloApproval.objects.filter(target_type=target_type, target_id=target_id)
            .order_by("-id")
            .values_list("basis", flat=True)
            .first()
        )
        if basis:
            return sole_board.ALONE_WORDS if basis == sole_board.BASIS else ALONE_WORDS
        # Under its approval rule, or small enough (D-ONE-APPROVER).
        if ApprovalRuleUse.objects.filter(target_type=target_type, target_id=target_id).exists():
            return "approved by one board member, as the board's rules allow"
    if not on() and sole_board.holds():
        return sole_board.ALONE_WORDS
    return ALONE_WORDS


def alone_ids(model, action: str | None = None) -> set[str]:
    from core.models import SoloApproval

    qs = SoloApproval.objects.filter(target_type=model._meta.label_lower)
    if action:
        qs = qs.filter(action=action)
    return set(qs.values_list("target_id", flat=True))


# --- Ending and re-entering -------------------------------------------------------------


def setup_complete() -> bool:
    """Every work step of the current wizard run is completed (skipped steps
    still count as not done)."""
    from community import setup

    run = setup.current_run()
    return run is not None and setup.every_step_left(run) == 0


def check_complete(*, actor=None, request=None):
    """Switch setup mode off for good once setup is complete (called after
    each wizard step and finish). Returns the record or None."""
    from core.models import SetupModeEvent

    if not on() or not setup_complete():
        return None
    with transaction.atomic():
        row = SetupModeEvent.objects.create(
            kind=SetupModeEvent.Kind.COMPLETED,
            by=None if actor is policy.SYSTEM else actor,
            reason="every setup step complete",
        )
        _audit("setup_mode.ended", actor, request, how="complete")
        _tell_board(
            "Initial setup mode has ended",
            "Every step of the Setup guide is complete, so initial setup mode switched "
            "off by itself. From now on actions that need two people need two board members "
            "again, waiting periods apply, and a sysadmin can switch on Allow live payments.",
        )
    return row


def end_early(*, actor, request=None):
    from core.models import SetupModeEvent

    policy.require(actor, "setup_mode.end")
    if not on():
        raise SetupModeError("Initial setup mode is already off.")
    with transaction.atomic():
        row = SetupModeEvent.objects.create(
            kind=SetupModeEvent.Kind.ENDED_EARLY, by=actor, reason="ended early"
        )
        _audit("setup_mode.ended", actor, request, how="early")
        _tell_board(
            "Initial setup mode was ended early",
            f"{_name(actor)} ended initial setup mode before every setup step was complete. "
            "Actions that need two people need two board members again.",
        )
    return row


def reentry_allowed() -> bool:
    """Only where demo data is allowed: the POC or local development. Never
    with production settings (they force ``SEED_DEMO_ALLOWED`` off off the
    POC) and never on the production deployment."""
    stage = getattr(settings, "DEPLOYMENT_STAGE", "local")
    return bool(settings.SEED_DEMO_ALLOWED) and stage in REENTRY_STAGES


def reenter(*, actor, request, reason: str = ""):
    from core import demo_mode, fresh_mfa
    from core.models import SetupModeEvent

    if not reentry_allowed():
        _audit("setup_mode.refused", actor, request, "denied", what="reenter")
        raise SetupModeError(
            "Initial setup mode can be entered again only on the test server (the POC), "
            "never in production."
        )
    policy.require(actor, "setup_mode.reenter")
    if demo_mode.switched(request) or not fresh_mfa.is_fresh(request):
        raise SetupModeError(
            fresh_mfa.refusal(
                request,
                "Confirm it's you with your passkey or authenticator app first, then try again.",
            )
        )
    if on():
        raise SetupModeError("Initial setup mode is already on.")
    reason = " ".join((reason or "").split())[:300] or "testing"
    with transaction.atomic():
        row = SetupModeEvent.objects.create(
            kind=SetupModeEvent.Kind.REENTERED, by=actor, reason=reason
        )
        _audit("setup_mode.reentered", actor, request)
        _tell_board(
            "Initial setup mode was entered again",
            f"{_name(actor)} entered initial setup mode again on the test server ({reason}). "
            "Until it ends, one board member can approve everything and live payments "
            "can't be switched on. It ends when setup is complete or a board member ends it.",
        )
    return row


# --- Reopening by two board members (D-SETUPREOPEN) --------------------------------------


def pending_reopen():
    """The request to reopen setup mode that is waiting for a second board
    member, or None."""
    from core import delayed

    found = delayed.open_actions(REOPEN_KIND)
    return found[0] if found else None


def request_reopen(*, actor, request, reason: str):
    """One board member asks to reopen setup mode; a different board member
    must agree (``core.delayed.agree``). Nothing changes until then."""
    from core import approval_rules, demo_mode

    policy.require(actor, "setup_mode.reopen")
    if demo_mode.switched(request):
        raise SetupModeError("Stop viewing as someone else first.")
    approval_rules.require_fresh(REOPEN_RULE, request, error=SetupModeError)
    reason = " ".join((reason or "").split())[:200]
    if not reason:
        raise SetupModeError("Say why setup mode should be reopened.")
    from core.locks import lock

    with transaction.atomic():
        # One request at a time (0.105.0 review BUG-005): two board members
        # asking at once take turns here.
        lock("setup_mode.reopen", 1)
        if on():
            raise SetupModeError("Initial setup mode is already on.")
        if pending_reopen() is not None:
            raise SetupModeError(
                "A request to reopen setup mode is already waiting for a second board member."
            )
        action = approval_rules.propose(
            REOPEN_RULE,
            REOPEN_KIND,
            actor=actor,
            request=request,
            payload={"reason": reason},
            summary=f"Reopen initial setup mode ({reason})",
            delay_hours=0,
        )
        _audit("setup_mode.reopen_requested", actor, request, delayed_id=action.pk)
    return action


def _approver(action):
    from core.models import DelayedActionEvent

    row = (
        action.events.filter(kind=DelayedActionEvent.Kind.APPROVED)
        .select_related("by")
        .order_by("at", "id")
        .first()
    )
    return row.by if row is not None else None


def _apply_reopen(action) -> str:
    """The second board member agreed: setup mode is on again and a new
    Setup guide run starts (so it does not end at the next step saved)."""
    from django.core.exceptions import PermissionDenied

    from community import setup
    from core.models import SetupModeEvent

    if on():
        return "Initial setup mode is already on."
    approver = _approver(action)
    requester = action.proposed_by
    if approver is None or requester is None or approver.pk == requester.pk:
        return "A different board member must agree to reopen setup mode."
    if not (requester.is_active and _board(requester)):
        # 0.105.0 review EXP-003: the one who asked has left the board since.
        return "The board member who asked is no longer on the board; ask again."
    reason = str((action.payload or {}).get("reason") or "")[:300] or "reopened"
    SetupModeEvent.objects.create(kind=SetupModeEvent.Kind.REOPENED, by=requester, reason=reason)
    run = setup.current_run()
    if run is None or setup.every_step_left(run) == 0:
        # Setup mode is on either way; without the permission the board
        # starts the run from the Setup guide.
        with contextlib.suppress(PermissionDenied):
            setup.start_run(actor=approver)
    _audit("setup_mode.reopened", approver, None, delayed_id=action.pk)
    _tell_board(
        "Initial setup mode was reopened",
        f"{_name(requester)} asked to reopen initial setup mode ({reason}) and "
        f"{_name(approver)} agreed, so it is on again for at most {REOPEN_HOURS} hours. Until "
        "it ends, either of them, with a fresh passkey or app check, can approve anything that "
        "needs a second person, and notice periods take effect at once. Disbursement checks "
        "and new live payment keys are refused; "
        + (
            "live payments are off and can't be switched on until it ends"
            if _live_payments_off()
            else "owners' payments keep working"
        )
        + ". It ends after "
        f"{REOPEN_HOURS} hours, when the new Setup guide run is complete, or when a board "
        "member ends it.",
    )
    return ""


def end_lapsed_reopen(now=None):
    """Record the end of a reopening whose REOPEN_HOURS have passed (called
    with the notices every 15 minutes, ``core.delayed.apply_due``). Returns
    the record or None."""
    from core.locks import lock
    from core.models import SetupModeEvent

    now = now or timezone.now()
    row = latest()
    if row is None or row.kind != SetupModeEvent.Kind.REOPENED:
        return None
    if now < row.at + datetime.timedelta(hours=REOPEN_HOURS):
        return None
    with transaction.atomic():
        lock("setup_mode.reopen", 1)
        if latest() != row:
            return None
        ended = SetupModeEvent.objects.create(
            kind=SetupModeEvent.Kind.TIME_UP, reason=f"{REOPEN_HOURS} hours after reopening"
        )
        _audit("setup_mode.ended", how="time_up")
        _tell_board(
            "Initial setup mode has ended",
            f"Initial setup mode, reopened {REOPEN_HOURS} hours ago, ended by itself. Actions that "
            "need two people need two board members again.",
        )
    return ended


def _reopen_url(action) -> str:
    from django.urls import reverse

    return reverse("setup_mode")


def register_delayed() -> None:
    from core import delayed

    delayed.register(
        REOPEN_KIND,
        delayed.Handler(
            apply=_apply_reopen,
            url=_reopen_url,
            area="Security",
            agree_needs_fresh=True,
            expires_hours=REOPEN_EXPIRES_HOURS,
            rule_key=REOPEN_RULE,
            refuse_switched=True,
            decision_kind="setup_reopen",
        ),
    )


def _name(user) -> str:
    try:
        from core.people import display_name

        return display_name(user)
    except Exception:  # a name is only a courtesy here
        return "A board member"


# --- No real money while one person holds every power ------------------------------------


def refuse_live_keys(service_key: str, values: dict) -> None:
    """Keys and connections, in setup mode: live payments can't be switched
    on, no live Stripe financial account key and no bank feed but
    SimpleFIN's demo bridge. In the first setup a live payments key is
    accepted, because nothing can be charged with it (D-LIVE-KEY-EARLY); in
    one two board members reopened (D-SETUPREOPEN) owners may already be
    paying, so it is refused, live payments on or off: one person could
    otherwise change where owners' payments go."""
    from core.credentials import CredentialError

    if not on():
        return
    if service_key == "stripe":
        key = str(values.get("STRIPE_SECRET_KEY") or "").strip()
        if key.startswith(LIVE_STRIPE_PREFIXES) and reopened():
            _audit("setup_mode.refused", what="stripe_live_key")
            raise CredentialError(
                "Setup mode was reopened, so a new live Stripe key is refused: one person could "
                "change where owners' payments go. Enter it after setup mode ends."
            )
    live = str(values.get("PAYMENTS_LIVE_ALLOWED")).lower() == "true"
    if service_key == "payments_live" and live:
        _audit("setup_mode.refused", what="payments_live")
        raise CredentialError(
            "Live payments cannot be allowed while the portal is in setup mode: one person "
            "can approve everything until setup is complete."
        )
    from core.credentials import BANK_FEED_CREDENTIALS

    provider, name = BANK_FEED_CREDENTIALS.get(service_key, ("", ""))
    if provider == "simplefin" and values.get(name):
        refuse_live_simplefin(str(values[name]))
    key = str(values.get(name) or "").strip() if provider == "stripe_fa" else ""
    if key.startswith(LIVE_STRIPE_PREFIXES):
        # A Stripe financial account (D148): test-mode keys only, as payments.
        _audit("setup_mode.refused", what="stripe_fa_live_key")
        raise CredentialError(
            "Initial setup mode is on, so live Stripe keys are refused: one person can "
            "approve everything until setup is complete. Use a test-mode key (rk_test_...) now "
            "and enter the live key after setup mode ends."
        )


# SimpleFIN's demo bridge: fictional accounts, no real bank behind them.
SIMPLEFIN_DEMO_HOSTS = ("beta-bridge.simplefin.org",)


def refuse_live_simplefin(value: str) -> None:
    """In setup mode, a SimpleFIN Setup Token or Access URL must be for the
    demo bridge. Called before a Setup Token is claimed (claiming uses it
    up), and again on save. Raises CredentialError; nothing is logged of the
    value."""
    from core.credentials import CredentialError
    from ledger.bankfeeds import simplefin

    if not on():
        return
    if simplefin.host_of(value) not in SIMPLEFIN_DEMO_HOSTS:
        _audit("setup_mode.refused", what="simplefin_live")
        raise CredentialError(
            "Initial setup mode is on, so only SimpleFIN's demo bridge "
            "(beta-bridge.simplefin.org) can be connected: one person can approve everything "
            "until setup is complete. Connect the real bank after setup mode ends."
        )


# Owner 2026-12-13 (decision card): while setup mode is REOPENED on a live
# portal, owners' payments keep working (Pay online, saved-bank payments,
# automatic payments, and the payment sync that records them). Disbursement
# checks and new live keys stay refused.
OWNER_PAYMENTS = ("one_time_checkout", "autopay_charge")


def reopened() -> bool:
    """Setup mode is on because two board members reopened it
    (D-SETUPREOPEN), not a fresh install or the test server's re-entry."""
    from core.models import SetupModeEvent

    if not on():
        return False
    row = latest()
    return row is not None and row.kind == SetupModeEvent.Kind.REOPENED


def holds_owner_payments() -> bool:
    """Owners' payments wait: setup mode is on and was not reopened."""
    return on() and not reopened()


def moves_real_money(livemode: bool | None = None) -> bool:
    return bool(livemode) or getattr(settings, "DEPLOYMENT_STAGE", "local") == "production"


def refuse_real_money(what: str, *, livemode: bool | None = None) -> None:
    """Refuse a payment that would move real money while setup mode is on:
    a live Stripe key, or the production deployment."""
    if what in OWNER_PAYMENTS and reopened():
        return
    if on() and moves_real_money(livemode):
        _audit("setup_mode.refused", what=what[:40])
        raise SetupModeError(
            "Initial setup mode is on, so payments that move real money are refused until "
            "setup is complete."
        )


# --- What pages show --------------------------------------------------------------------


def banner(request) -> dict | None:
    """The banner on every staff page while setup mode is on."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return None
    cached = getattr(request, "_setup_mode_banner", False)
    if cached is not False:
        return cached
    data = None
    from core.navigation import STAFF_GROUPS

    if policy.roles_for(user).groups & STAFF_GROUPS and on():
        from core import fresh_mfa

        data = {
            "text": BANNER,
            "reopened": reopened(),
            "payments_off": _live_payments_off(),
            "fresh": fresh_mfa.is_fresh(request),
            "board": _board(user),
        }
    request._setup_mode_banner = data
    return data


def history(limit: int = 20) -> list:
    return list(_events().select_related("by").order_by("-at", "-id")[:limit])


def solo_history(limit: int = 50) -> list:
    from core.models import SoloApproval

    return list(
        SoloApproval.objects.filter(basis="setup_mode")
        .select_related("by")
        .order_by("-at", "-id")[:limit]
    )


def _live_payments_off() -> bool:
    """On the live portal with Allow live payments off: a reopened setup mode then keeps
    nobody's payments working (#482 SIR-6104)."""
    from payments import providers

    return providers.live_payments_wait()


def status() -> dict:
    row = latest()
    return {
        "on": on(),
        "latest": row,
        "since": row.at if row is not None else None,
        "complete": setup_complete(),
        "reentry_allowed": reentry_allowed(),
        "pending_reopen": pending_reopen(),
        "reopened": reopened(),
        "payments_off": _live_payments_off(),
        "at": timezone.now(),
    }
