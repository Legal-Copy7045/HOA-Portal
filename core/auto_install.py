"""Install new releases automatically, on test systems only (D-AUTOINSTALL,
owner 2026-12-11: "a test system only auto update feature that will install
as soon as it sees a new main release as being available. Test only").

* Where: a test system, which is a POC install (``DEPLOYMENT_STAGE`` exactly
  ``poc``; the test box is one too), the same line Use preview (D198) draws.
  Never the production stage: there the switch is not shown, this service
  refuses to turn it on (audited), and the server's update agent, which
  reads the stage from the server's own ``.env``, ignores the database value
  and turns it off every minute (``infra/poc/portal-agent.sh``,
  ``lib.sh auto_install_allowed``). Make this the production site (D178) is
  one way, so a production site cannot become a test system again from the
  portal.
* What: when the agent's update check (every 15 minutes, or Check now) finds
  a newer release tag ``v<VERSION>`` on main (D90: never an unreleased main
  commit, never the ``ALLOW_BRANCH`` branch), it asks for the install
  itself; the next minute installs it exactly like Install now (the same
  script, result, email to the sysadmins and timeline entry). A server on a
  preview or another branch is left alone.
* Failure: a failed install is shown and emailed as any other. The agent
  never asks twice for the same release (``UpdateStatus.auto_install_commit``
  is the release commit the last install went for), so it waits for a
  person or for the next release.
* Stays on: release after release, a failure and a refresh of the test box
  included (refresh-test-copy.sh keeps the box's own value), until a
  sysadmin turns it off (owner 2026-12-11: "if you make 3 releases
  overnight, I want the test system to take all 3").
* Who: a sysadmin (``system.run_task``), audited. No second person and no
  fresh check: the switch only installs reviewed release tags, which the
  same sysadmin may already install with Install now.
"""

from __future__ import annotations

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core import policy

PERMISSION = "system.run_task"


class AutoInstallRefused(Exception):
    """Not a test system: the switch cannot be turned on here."""


def offered() -> bool:
    """A test system: exactly the POC stage, as the agent requires."""
    return getattr(settings, "DEPLOYMENT_STAGE", "production") == "poc"


def is_on(status=None) -> bool:
    """On only where offered: a value carried onto another stage counts as off."""
    if not offered():
        return False
    if status is None:
        from core.models import UpdateStatus

        status = UpdateStatus.objects.filter(pk=1).first()
    return bool(getattr(status, "auto_install", False))


def summary(user=None, status=None) -> dict | None:
    """What System status and Server tasks show; None off a test system."""
    if not offered():
        return None
    if status is None:
        from core.models import UpdateStatus

        status = UpdateStatus.objects.filter(pk=1).first()
    on = is_on(status)
    last_auto = bool(status is not None and getattr(status, "auto_requested", False))
    return {
        "on": on,
        "can_change": user is not None and policy.can(user, PERMISSION),
        # The install in progress or last finished was asked for by the agent.
        "last_auto": last_auto,
        # A release that failed is not tried again by itself.
        "waiting_after_failure": on and last_auto and getattr(status, "state", "") == "failed",
    }


RULE = "server.auto_install"  # its approval rule (D181, core.approval_rules; owner 2026-12-11)


# approval-rule: server.auto_install — one sysadmin with a fresh passkey or
# authenticator check to turn it on (owner 2026-12-11); the board is told.
# Turning it off never asks.
def set_auto_install(actor, on: bool, *, request=None) -> bool:
    """Switch automatic installs on or off. Returns the new value."""
    from audit.services import record_event
    from core import approval_rules
    from core.models import UpdateStatus

    policy.require(actor, PERMISSION)
    if on and not offered():
        record_event(
            "system.auto_install_refused",
            actor=actor,
            request=request,
            outcome="denied",
            metadata={"stage": str(getattr(settings, "DEPLOYMENT_STAGE", ""))[:20]},
        )
        raise AutoInstallRefused(
            "Automatic installs are for test systems only; the production site never "
            "installs by itself."
        )
    if on:
        approval_rules.require_fresh(RULE, request, error=AutoInstallRefused)
        if approval_rules.alone(RULE, actor, request) != approval_rules.BASIS_RULE:
            raise AutoInstallRefused(
                approval_rules.refusal(
                    RULE, "Confirm it's you again, then turn it on.", request=request
                )
            )
    with transaction.atomic():
        UpdateStatus.get()
        status = UpdateStatus.objects.select_for_update().get(pk=1)
        status.auto_install = bool(on)
        fields = ["auto_install"]
        if not on and status.auto_requested and status.state == "requested":
            # 0.97.0 review BUG-002: an automatic install still waiting is
            # cancelled with the switch, never installed a minute later.
            status.state = "idle"
            status.state_changed_at = timezone.now()
            status.auto_requested = False
            status.message = (
                "An automatic install was canceled: automatic installs were switched off."
            )
            fields += ["state", "state_changed_at", "auto_requested", "message"]
        status.save(update_fields=fields)
    record_event("system.auto_install", actor=actor, request=request, metadata={"on": bool(on)})
    if on:
        approval_rules.record_alone(
            RULE, actor, request, "auto_install_on", status, basis=approval_rules.BASIS_RULE
        )
        _tell_board(actor)
    return bool(on)


def _tell_board(actor) -> None:
    """The board is told when automatic installs are turned on (its approval rule)."""
    import logging

    from django.urls import reverse

    from comms.notify import mail_board
    from community.services import board_emails
    from core.people import display_name

    link = settings.PORTAL_BASE_URL + reverse("sysadmin_area", args=["updates"])
    body = (
        f"{display_name(actor) or 'A sysadmin'} turned on Install new releases automatically "
        "on this test system. From now on each new release installs here by itself within "
        "about 15 minutes of being released, without anyone reading its notes first. The live "
        "site never installs by itself.\n\n"
        f"See it: {link}"
    )
    try:
        mail_board(board_emails(), subject="Automatic installs turned on (test system)", body=body)
    except Exception as exc:  # the switch stands; only the notice failed
        logging.getLogger(__name__).warning(
            "auto_install.board_not_told", extra={"exc_type": type(exc).__name__}
        )
