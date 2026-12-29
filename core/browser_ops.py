"""Server set-up from the browser (decision D136).

The steps that used to say "ask whoever manages the server" are server tasks
here: a sysadmin starts each from its own page (Server tasks), with a fresh
passkey or authenticator check (``core.fresh_mfa``), a confirmation saying
what it does and, for the server's own secrets and the recovery kit, the
approval of a board member who did not ask (``HostTaskDecision``, the D93
rule: taken alone, and recorded so, only while no other board member could
approve, or in setup mode). Every request, decision and result is audited
and the board is told.

Server secrets never pass through the browser: the agent makes the new value
on the server, writes it to the root-only ``.env`` and restarts what needs
it (``infra/poc/server-secrets.sh``); the portal only records that it
happened. The one exception, a new Cloudflare tunnel token (made by
Cloudflare, not by the server), and the other secrets a person types for the
agent (an earlier Django secret key, a recovery kit's passphrase) are
sealed to the agent's own key (``core.agent_seal``) and never stored.

Not offered, on purpose: rotating AUDIT_HASH_KEY. It keys the hashes of
unknown sign-in addresses in the audit log and of bounced email addresses;
a new key would make every earlier hash unmatchable (old bounces would stop
blocking an address, and the board could no longer check an address against
old audit records), so it stays fixed (D136).
"""

from __future__ import annotations

import datetime
import logging
import re

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from core import host_tasks, policy
from core.host_tasks import HostTaskRefused
from core.models import HostTask, HostTaskDecision

logger = logging.getLogger(__name__)

Kind = HostTask.Kind
State = HostTask.State

APPROVAL_HOURS = 48  # an unapproved request lapses
INPUT_HOURS = 24  # an approved token replacement waits this long for the token
OPEN_STATES = (State.APPROVAL, State.INPUT)
# Tasks that carry the saved Ubuntu Pro token: the worker seals it for the
# agent (D-KEYS, 2026-12-02), so they wait as "sealing" until it has.
WORKER_SEALS = frozenset({Kind.LIVEPATCH_ON})


from core.guarded_tasks import GUARDED, OWN_PAGE, Guarded, page_for  # noqa: E402,F401

# --- Setup mode (b-seclevel) ------------------------------------------------------------


def setup_mode() -> bool:
    """Whether the portal is in initial setup mode (D112): ``core.setup_mode.on()``,
    read directly. A failure to read it is an error, never a silent "no"."""
    from core import setup_mode as mode

    return mode.on()


# --- Requests -------------------------------------------------------------------------


def _other_approver_exists(actor) -> bool:
    from core.credentials import _other_approver_exists as other

    return other(actor)


RULE = "server.guarded_task"  # its approval rule (D181, core.approval_rules)


def alone_in_setup_mode(actor, request) -> str:
    """The rule's fallbacks let this person complete a guarded task alone
    (D112 setup mode, D177 the sole board member): the basis, or ""."""
    from core import approval_rules

    return approval_rules.fallback(RULE, actor, request)


def _nobody_else(actor) -> bool:
    """No other board member has signed up with a second factor (the D93
    rule for email), as the row's "sole board member" fallback allows."""
    from core import approval_rules

    return bool(approval_rules.value(RULE, approval_rules.FALLBACK_SOLE)) and not (
        _other_approver_exists(actor)
    )


def approves_alone(actor, request=None) -> bool:
    """Taken without a second person: the rule set to one board member, in
    setup mode by a board member with a fresh second factor (D112), or while
    no other board member has signed up with a second factor (the D93 rule
    for email)."""
    from core import approval_rules

    # "One board member" means a board member (0.87.0 security review B2): a
    # sysadmin who is not on the board always needs one to approve.
    return (
        (not approval_rules.needs_second(RULE) and approval_rules._board(actor))
        or bool(alone_in_setup_mode(actor, request))
        or _nobody_else(actor)
    )


def _check_person(actor, request, spec: Guarded) -> None:
    from core import demo_mode, fresh_mfa, preview

    demo_mode.refuse_switched(request, error=HostTaskRefused)
    policy.require(actor, "system.run_task")
    if request is not None and preview.current_for(request.user) is not None:
        raise HostTaskRefused("Leave the homeowner view first.")
    if spec.fresh and (request is None or not fresh_mfa.is_fresh(request)):
        raise HostTaskRefused(fresh_mfa.refusal(request))


def offered_problem(kind: str) -> str:
    """Why a task cannot be asked for here now ("" when it can)."""
    from core import file_store

    if kind == Kind.FILES_TO_R2:
        return file_store.move_problem("r2")
    if kind == Kind.FILES_TO_LOCAL:
        return file_store.move_problem("local")
    if kind == Kind.FILES_REMOVE_LOCAL:
        return file_store.move_problem("remove_local")
    if kind == Kind.DR_TEST:
        from core import dr_test

        return dr_test.preflight_problem()
    if kind == Kind.BACKUP:
        from core import backup_now

        return backup_now.preflight_problem()
    if kind == Kind.SEND_TEST_COPY:
        from core import testcopy_tasks

        return testcopy_tasks.send_ready()
    if kind == Kind.REFRESH_TEST_COPY:
        from core import testcopy_tasks

        return testcopy_tasks.refresh_ready()
    if kind == Kind.RESTORE_KIT:
        # EXP-002: never on a server that is already set up (the agent checks too).
        from core import recovery_kit

        return recovery_kit.restore_problem()
    if kind == Kind.MAKE_PRODUCTION:
        from core import make_production

        return make_production.preflight_problem()
    return ""


def pending(kind: str | None = None):
    """Open requests (waiting for a board member or for the token)."""
    expire_stale()
    qs = HostTask.objects.filter(state__in=OPEN_STATES).select_related("requested_by")
    return qs.filter(kind=kind) if kind else qs


@sensitive_variables("sealed_input", "payload")
def request(
    actor,
    kind: str,
    *,
    request=None,
    confirmation: str = "",
    sealed_input: str = "",
    payload: str = "",
    run_after=None,
    reason: str = "",
) -> HostTask:
    """Ask for a guarded server task. Returns the ``HostTask``: waiting for a
    board member, or (no second person needed) for the token, or requested.
    ``reason``: required for a task that asks for one (``Guarded.reason``),
    kept on the request and emailed to the board and the sysadmins; never
    sent to the server and never in the audit log (its length only)."""
    from audit.services import record_event

    spec = GUARDED.get(kind)
    if spec is None:
        raise HostTaskRefused("That task is not offered on this server.")
    if kind == Kind.INSTALL_PREVIEW:
        # D198: only through core.release_preview (the tag the agent found,
        # its own approval rule, never the production stage).
        raise HostTaskRefused("Start this from its own page.")
    _check_person(actor, request, spec)
    if spec.word and confirmation != spec.word:
        raise HostTaskRefused(f"Type {spec.word} in capitals to confirm.")
    if not spec.word and confirmation != "on":
        raise HostTaskRefused("Check the confirmation first.")
    reason = " ".join((reason or "").split())[:300] if spec.reason else ""
    if spec.reason and len(reason) < 5:
        raise HostTaskRefused("Say why (at least a few words): the board is told.")
    problem = offered_problem(kind)
    if problem:
        raise HostTaskRefused(problem)
    if pending(kind).exists():
        raise HostTaskRefused("This is already waiting for a decision. Open it below.")
    if HostTask.objects.filter(kind=kind, state=State.SEALING).exists():
        raise HostTaskRefused("This is already being handed to the server. Open it below.")
    from core import approval_rules

    in_setup_mode = alone_in_setup_mode(actor, request) if spec.approval else ""
    # The row set to "one board member": the requester alone only when on the
    # board, with the page's fresh check (0.87.0 security review B2, B4).
    by_rule = (
        approval_rules.BASIS_RULE
        if spec.approval
        and not approval_rules.needs_second(RULE)
        and approval_rules._board(actor)
        and approval_rules.alone(RULE, actor, request) == approval_rules.BASIS_RULE
        else ""
    )
    needs_board = spec.approval and not (by_rule or in_setup_mode or _nobody_else(actor))
    if needs_board:
        state = State.APPROVAL
    elif spec.input:
        state = State.INPUT
    elif run_after is not None:
        state = State.SCHEDULED  # the agent requests it when due (Restart tonight)
    else:
        state = State.REQUESTED
    if state == State.REQUESTED and kind in WORKER_SEALS:
        state = State.SEALING  # the worker seals the saved token first (D-KEYS)
    if kind == Kind.REBOOT_SERVER:
        _check_reboot()
    try:
        with transaction.atomic():
            if state == State.SCHEDULED:
                run_after = host_tasks.window_start(kind)
            task = HostTask.objects.create(
                kind=kind,
                requested_by=actor,
                requested_by_user_id=getattr(actor, "pk", None),
                state=state,
                sealed_input=sealed_input,
                payload=payload,
                reason=reason,
                approved_at=None if needs_board else timezone.now(),
                run_after=run_after,
            )
            if state == State.SEALING:
                host_tasks.queue_pro_token(task)
            if spec.approval and not needs_board:
                # Recorded so: nobody else could approve (D93 rule, setup mode).
                HostTaskDecision.objects.create(
                    task=task, decision=HostTaskDecision.Decision.APPROVE, by=actor, alone=True
                )
                if by_rule and not in_setup_mode:
                    approval_rules.record_alone(
                        RULE, actor, request, "server_task", task, basis=by_rule
                    )
                elif in_setup_mode:
                    approval_rules.record_alone(
                        RULE, actor, request, "server_task", task, basis=in_setup_mode
                    )
    except IntegrityError as exc:
        raise HostTaskRefused(
            "Another server task is already waiting or running. Try again once it has finished."
        ) from exc
    record_event(
        "system.task_requested",
        actor=actor,
        request=request,
        metadata={
            "kind": kind,
            "waits_for_board": needs_board,
            **({"reason_chars": len(reason)} if spec.reason else {}),
        },
    )
    if spec.reason:
        _tell_sysadmins(
            task,
            f"Server task asked: {spec.label}",
            f"{_name(actor)} asked for “{spec.label}” on {_when(task.requested_at)}.\n"
            f"Reason given: {reason}",
        )
    if spec.approval:
        _tell_board(
            task,
            f"Approval needed: {spec.label}" if needs_board else f"Server task: {spec.label}",
            f"{_name(actor)} asked for “{spec.label}” on {_when(task.requested_at)}. "
            + (f"Reason given: {reason}. " if reason else "")
            + (
                f"It starts once another board member approves it, within {APPROVAL_HOURS} "
                "hours; otherwise it lapses. If you did not expect this, refuse it."
                if needs_board
                else "It went ahead without a second board member because "
                + (
                    "the portal is in setup mode."
                    if in_setup_mode
                    else "nobody else could approve it yet."
                )
            ),
        )
    return task


def _check_reboot() -> None:
    """Never a server restart while a backup, restore, update or another
    restart is running or waiting (the agent checks the backup timer too)."""
    from core.models import UpdateStatus

    busy = HostTask.objects.filter(state__in=HostTask.ACTIVE).first()
    if busy is not None:
        raise HostTaskRefused(
            f"“{busy.get_kind_display()}” is waiting or running: restart the server once it "
            "has finished."
        )
    if UpdateStatus.objects.filter(pk=1, state__in=["requested", "running"]).exists():
        raise HostTaskRefused("An update is being installed: restart the server afterwards.")
    if HostTask.objects.filter(kind=Kind.REBOOT_SERVER, state=State.SCHEDULED).exists():
        raise HostTaskRefused("A restart is already set for the restart window.")


def reboot_status() -> dict:
    """Whether the server needs a restart (the agent reads
    /var/run/reboot-required each minute): since when, how many packages."""
    import datetime as dt

    from core.models import UpdateStatus

    status = UpdateStatus.objects.filter(pk=1).first()
    states = (status.host_security if status else None) or {}
    states = states if isinstance(states, dict) else {}
    needed = states.get("reboot") == "yes"
    since = None
    raw = str(states.get("reboot_since") or "")
    if needed and raw.isdigit():
        since = dt.datetime.fromtimestamp(int(raw), tz=dt.UTC)
    pkgs = str(states.get("reboot_pkgs") or "0")
    return {
        "reported": "reboot" in states,
        "needed": needed,
        "since": since,
        "packages": int(pkgs) if pkgs.isdigit() else 0,
        "scheduled": HostTask.objects.filter(
            kind=Kind.REBOOT_SERVER, state=State.SCHEDULED
        ).first(),
        "last": HostTask.objects.filter(kind=Kind.REBOOT_SERVER)
        .exclude(state=State.SCHEDULED)
        .first(),
    }


def expire_stale(now=None) -> int:
    """Lapse requests nobody approved in time, and approved token
    replacements nobody completed. Returns how many."""
    now = now or timezone.now()
    lapsed = HostTask.objects.filter(
        state=State.APPROVAL, requested_at__lt=now - datetime.timedelta(hours=APPROVAL_HOURS)
    ).update(
        state=State.REFUSED,
        finished_at=now,
        summary="Lapsed: no board member approved it in time.",
        sealed_input="",
        payload="",
    )
    lapsed += HostTask.objects.filter(
        state=State.INPUT, approved_at__lt=now - datetime.timedelta(hours=INPUT_HOURS)
    ).update(
        state=State.REFUSED,
        finished_at=now,
        summary="Lapsed: the new value was not entered in time.",
        sealed_input="",
        payload="",
    )
    lapsed += host_tasks.lapse_sealing(now)
    return lapsed


def _may_decide(user, task) -> bool:
    """Board members decide guarded tasks; a preview of the next release
    (D198, its approval rule set to a second person) may also be approved
    by another sysadmin."""
    if policy.can(user, "system.approve_keys"):
        return True
    return task.kind == Kind.INSTALL_PREVIEW and policy.can(user, "system.run_task")


def can_decide(user, task) -> bool:
    from core import conflicts

    return (
        task.state == State.APPROVAL
        and _may_decide(user, task)
        and not conflicts.own_matter(user, task)
        and not HostTaskDecision.objects.filter(task=task, by=user).exists()
    )


def decide(actor, task, decision: str, *, request=None) -> HostTask:
    """A board member approves or refuses a waiting request, or its
    requester cancels it (until it starts)."""
    from audit.services import record_event
    from core import conflicts, demo_mode, fresh_mfa

    expire_stale()
    task.refresh_from_db()
    spec = GUARDED.get(task.kind)
    if spec is None:
        raise HostTaskRefused("Unknown task.")
    demo_mode.refuse_switched(request, error=HostTaskRefused)
    # D168: deciding a task that rotates a secret, makes or restores a
    # recovery kit or removes files needs a fresh check; cancelling never does.
    if decision != "cancel" and spec.fresh and (request is None or not fresh_mfa.is_fresh(request)):
        raise HostTaskRefused(fresh_mfa.refusal(request))
    if decision == "cancel":
        if getattr(actor, "pk", None) != task.requested_by_id and not (
            task.state == State.SCHEDULED and policy.can(actor, "system.run_task")
        ):
            raise HostTaskRefused("Only the person who asked can cancel it.")
        if task.state not in (*OPEN_STATES, State.SCHEDULED):
            raise HostTaskRefused("It can no longer be canceled.")
    elif decision in ("approve", "reject"):
        if not _may_decide(actor, task):
            policy.require(actor, "system.approve_keys")
        conflicts.refuse(
            actor,
            task,
            area="server_tasks",
            action=decision,
            request=request,
            error=HostTaskRefused,
            message="You asked for this, so another board member has to decide on it.",
        )
        if task.state != State.APPROVAL:
            raise HostTaskRefused("This is not waiting for a decision.")
        if HostTaskDecision.objects.filter(task=task, by=actor).exists():
            raise HostTaskRefused("You have already decided on this.")
        if decision == "approve" and task.kind == Kind.SEND_TEST_COPY:
            from core import testcopy_tasks

            problem = testcopy_tasks.send_ready()
            if problem:
                raise HostTaskRefused(problem)
        if decision == "approve" and task.kind == Kind.INSTALL_PREVIEW:
            from core import release_preview

            problem = release_preview.approve_problem(task)
            if problem:
                raise HostTaskRefused(problem)
        if decision == "approve" and task.kind == Kind.RESTORE_KIT:
            from core import recovery_kit

            problem = recovery_kit.restore_problem()
            if problem:
                raise HostTaskRefused(problem)
    else:
        raise HostTaskRefused("Unknown decision.")
    try:
        with transaction.atomic():
            locked = HostTask.objects.select_for_update().get(pk=task.pk)
            if locked.state not in (*OPEN_STATES, State.SCHEDULED):
                raise HostTaskRefused("This was decided a moment ago.")
            HostTaskDecision.objects.create(task=locked, decision=decision, by=actor)
            now = timezone.now()
            if decision == "approve":
                locked.approved_at = now
                locked.state = State.INPUT if spec.input else State.REQUESTED
                if locked.state == State.REQUESTED and locked.kind in WORKER_SEALS:
                    locked.state = State.SEALING
                    host_tasks.queue_pro_token(locked)
                locked.save(update_fields=["approved_at", "state"])
            else:
                locked.state = State.REFUSED
                locked.finished_at = now
                locked.sealed_input = ""
                locked.payload = ""
                locked.summary = (
                    "Refused by a board member." if decision == "reject" else "Canceled."
                )
                locked.save(
                    update_fields=["state", "finished_at", "sealed_input", "payload", "summary"]
                )
    except IntegrityError as exc:
        raise HostTaskRefused(
            "Another server task is waiting or running. Approve this once it has finished."
        ) from exc
    record_event(
        "system.task_decided",
        actor=actor,
        request=request,
        target=locked,
        metadata={"kind": task.kind, "decision": decision},
    )
    words = {"approve": "approved", "reject": "refused", "cancel": "canceled"}[decision]
    _tell_board(
        locked,
        f"{spec.label}: {words}",
        f"{_name(actor)} {words} “{spec.label}”, asked for by "
        f"{_name(task.requested_by)} on {_when(task.requested_at)}.",
    )
    return locked


_TOKEN_RE = re.compile(r"^[A-Za-z0-9+/=_-]{100,2000}$")
_KEY_RE = re.compile(r"^[A-Za-z0-9!#%&()*+,./:;<>?@\[\]^_{|}~-]{40,200}$")


@sensitive_variables("value", "sealed")
def submit_input(actor, task, value: str, *, request=None) -> HostTask:
    """The one-time form after approval: the new tunnel token (or an
    earlier secret key, or nothing for the keys kept on the server), sealed
    for the agent at once; the task is then requested."""
    from audit.services import record_event
    from core import agent_seal

    expire_stale()
    task.refresh_from_db()
    spec = GUARDED.get(task.kind)
    if spec is None or not spec.input:
        raise HostTaskRefused("This task takes nothing typed.")
    _check_person(actor, request, spec)
    if getattr(actor, "pk", None) != task.requested_by_id:
        raise HostTaskRefused("Only the person who asked enters it.")
    if task.state != State.INPUT:
        raise HostTaskRefused("This is not waiting for a value.")
    value = "".join((value or "").split()) if spec.input == "token" else (value or "").strip()
    if spec.input == "token":
        # A whole pasted line is fine: the token is the eyJ... part of it.
        match = re.search(r"eyJ[A-Za-z0-9+/=_-]{97,}", value)
        value = match.group(0) if match else value
        if not _TOKEN_RE.match(value):
            raise HostTaskRefused("That does not look like a Cloudflare tunnel token (eyJ...).")
    elif value and not _KEY_RE.match(value):
        raise HostTaskRefused("That does not look like a Django secret key.")
    try:
        sealed = agent_seal.seal(value) if value else ""
    except agent_seal.SealError as exc:
        raise HostTaskRefused(str(exc)) from exc
    try:
        with transaction.atomic():
            locked = HostTask.objects.select_for_update().get(pk=task.pk)
            if locked.state != State.INPUT:
                raise HostTaskRefused("This is not waiting for a value.")
            locked.sealed_input = sealed
            locked.state = State.REQUESTED
            locked.save(update_fields=["sealed_input", "state"])
    except IntegrityError as exc:
        raise HostTaskRefused(
            "Another server task is waiting or running. Enter it again once that has finished."
        ) from exc
    record_event(
        "system.task_input_given",
        actor=actor,
        request=request,
        target=locked,
        metadata={"kind": task.kind, "typed": bool(value)},
    )
    return locked


# --- Board notices (names only, never a value) ---------------------------------------


def _name(user) -> str:
    from core.credentials import _name as name

    return name(user)


def _when(at) -> str:
    from core.credentials import _when as when

    return when(at)


def _tell_sysadmins(task, subject: str, body: str) -> None:
    """The sysadmins too (a task that asks for a reason: 0.88.0)."""
    from django.conf import settings
    from django.core.mail import send_mail
    from django.urls import reverse

    from core.health import sysadmin_emails
    from core.site_name import short_name

    link = settings.PORTAL_BASE_URL + reverse("host_task_detail", args=[task.pk])
    from core.email import mail_audience

    with mail_audience(sysadmin_emails()):  # D-SENT-LIST
        for address in sysadmin_emails():
            try:
                send_mail(
                    f"[{short_name()}] {subject}",
                    f"{body}\n\nSee it: {link}\n\n-- \n{settings.SITE_NAME}",
                    None,
                    [address],
                )
            except Exception as exc:  # the request stands; only the notice failed
                logger.warning(
                    "browser_ops.sysadmins_not_told", extra={"exc_type": type(exc).__name__}
                )


def _tell_board(task, subject: str, body: str) -> None:
    from django.conf import settings
    from django.urls import reverse

    from comms.notify import mail_board
    from community.services import board_emails

    link = settings.PORTAL_BASE_URL + reverse("host_task_detail", args=[task.pk])
    try:
        # Never held in a digest (BUG-003): approval requests lapse after
        # APPROVAL_HOURS, and a task taken alone is a security notice.
        mail_board(board_emails(), subject=subject, body=f"{body}\n\nSee it: {link}", urgent=True)
    except Exception as exc:  # the request stands; only the notice failed
        logger.warning("browser_ops.board_not_told", extra={"exc_type": type(exc).__name__})


def board_items(user) -> list:
    """My items: guarded requests this board member may decide on, and a
    preview install another sysadmin may approve (D198; 2026-12-12 sweep:
    only board members saw it)."""
    if not policy.can(user, "system.approve_keys"):
        from core import approval_rules, release_preview

        # A sysadmin off the board: only a preview install can wait for them,
        # and only while its rule asks for a second person. The cheap state
        # first (their roles are on the login, then whether anything waits):
        # the operations permission is asked only when there is something to
        # show, so ordinary pages never check one (D97; 0.101.0 integration).
        if policy.SYSADMIN not in policy.roles_for(user).groups:
            return []
        if not approval_rules.needs_second(release_preview.RULE):
            return []
        if not pending().filter(state=State.APPROVAL).exists():
            return []
        if not policy.can(user, "system.run_task"):
            return []
    from django.urls import reverse

    from core.my_items import Item

    items = []
    for task in pending().filter(state=State.APPROVAL):
        if not can_decide(user, task):
            continue
        spec = GUARDED[task.kind]
        items.append(
            Item(
                "System administration",
                f"Server task: {spec.label}",
                "Needs a board member's approval",
                reverse("host_task_detail", args=[task.pk]),
                "warning",
                timezone.localdate(task.requested_at + datetime.timedelta(hours=APPROVAL_HOURS)),
                nav="",
                icon="key",
            )
        )
    return items


def update_items(user) -> list:
    """My items: a newer release is ready to install (owner 2026-12-12: "add a
    (1) to the system status or server tasks when there's a new version to
    install"). One item, counted on System status, for whoever may install
    it (``system.view_status``, as the install page asks). Nothing while an
    install is asked for, running or scheduled, or when the release on offer
    is older than the one running (D206). The state first: the permission is
    only asked when there is a release to show, so ordinary pages never check
    an operations permission (D97). Only a sysadmin's pages read the status
    (their roles are already on the login), so other pages cost no query."""
    if policy.SYSADMIN not in policy.roles_for(user).groups:
        return []
    from django.conf import settings
    from django.urls import reverse

    from core.my_items import Item
    from core.server_task_views import release_is_older

    status = host_tasks.status_row()
    if status is None or not status.behind:
        return []
    if status.state in ("requested", "running", "scheduled"):
        return []
    latest = (status.latest_version or "").strip()
    running = settings.APP_RELEASE
    if not latest or latest == running or release_is_older(latest, running):
        return []
    if not policy.can(user, "system.view_status"):
        return []
    from core import auto_install

    detail = (
        "Installs automatically on this test system"
        if auto_install.is_on(status)
        else "Read the release notes, then install now or tonight"
    )
    return [
        Item(
            "System administration",
            f"Version {latest} is ready to install",
            f"{detail} · this server runs {running}",
            reverse("sysadmin_area", args=["updates"]),
            "info",
            nav="sysadmin_home",
            icon="server",
        )
    ]


# --- What System status shows ---------------------------------------------------------

WATCHDOG_STALE = datetime.timedelta(minutes=25)


def server_channels(now=None) -> dict:
    """Which of the two server channels answer (D136): the update agent
    (every minute) and the health timer's watchdog (every 10 minutes).
    ``install_needed``: neither does, so only the one-time install command
    run again on the server can bring them back."""
    from core import host_tasks
    from core.models import UpdateStatus

    now = now or timezone.now()
    status = UpdateStatus.objects.filter(pk=1).first()
    agent = host_tasks.agent_ok(now)
    watchdog = bool(
        status and status.watchdog_seen_at and status.watchdog_seen_at > now - WATCHDOG_STALE
    )
    ever = bool(status and status.agent_seen_at)
    return {
        "agent": agent,
        "watchdog": watchdog,
        "ever": ever,
        "repair_agent": ever and not agent and watchdog,
        "repair_watchdog": agent and not watchdog and ever,
        "install_needed": ever and not agent and not watchdog,
        "orphans": _orphans(status),
    }


def _orphans(status) -> int:
    states = (status.host_security if status else None) or {}
    raw = str(states.get("tunnel_orphans") or "0") if isinstance(states, dict) else "0"
    return int(raw) if raw.isdigit() else 0
